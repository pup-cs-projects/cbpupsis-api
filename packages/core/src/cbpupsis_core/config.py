"""Application configuration.

All settings are read from the environment (via ``.env`` locally, or injected by
the platform in staging/production). This module is the single place secrets and
configuration are read; import ``settings`` elsewhere rather than reading the
environment directly. Deployed, the secrets themselves come from AWS Secrets
Manager and are copied into the environment first (:func:`load_deployed_secrets`).
"""

from __future__ import annotations

import json
import os
import re
from base64 import b64decode, urlsafe_b64decode
from collections.abc import MutableMapping
from decimal import Decimal
from functools import lru_cache
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

#: Names the deployed secret: set on every Lambda function (by cbpupsis-infra) to
#: the ARN of one Secrets Manager secret, a JSON object such as
#: ``{"DATABASE_URL": "...", "JWT_SECRET": "..."}``. Unset locally and in tests,
#: where nothing is fetched.
APP_SECRETS_ARN = "APP_SECRETS_ARN"

#: Where each role's portal runs locally, matching the dev stack's ports.
DEV_FRONTEND_URLS: dict[str, str] = {
    "student": "http://localhost:3000",
    "faculty": "http://localhost:3001",
    "admin": "http://localhost:3002",
    "superadmin": "http://localhost:3003",
}


#: A key id is written inside every encrypted value, so it stays short and plain.
_PII_KEY_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
#: The id the first encrypted rows (``enc:v1:``) are read with. Never current.
LEGACY_PII_KEY_ID = "v1"


def parse_pii_key(value: str) -> bytes:
    """Return the 32 bytes of an AES-256 key written as hex or base64.

    Both base64 alphabets are accepted, with or without padding. No error
    carries the value.
    """
    text = value.strip()
    if re.fullmatch(r"[0-9a-fA-F]{64}", text):
        key = bytes.fromhex(text)
    else:
        standard = text.rstrip("=").replace("-", "+").replace("_", "/")
        try:
            key = b64decode(standard + "=" * (-len(standard) % 4), validate=True)
        except ValueError:
            key = b""
    # 32 random bytes hold about 30 distinct values. Far fewer means a
    # placeholder or a typed phrase, not a generated key.
    if len(key) != 32 or len(set(key)) < 16:
        raise ValueError(
            "a PII encryption key must be 32 random bytes in hex or base64. "
            'Generate one with: python -c "import secrets; '
            'print(secrets.token_hex(32))"'
        )
    return key


@lru_cache(maxsize=8)
def _pii_keyring(key_id: str, key: str, previous: str) -> dict[str, bytes]:
    """Parse the PII settings into ``{key id: key}``, the current key included."""
    if not _PII_KEY_ID.match(key_id) or key_id == LEGACY_PII_KEY_ID:
        raise ValueError(
            "pii_encryption_key_id must be 1 to 32 letters, digits, '-' or '_', "
            f"and not {LEGACY_PII_KEY_ID!r}, which names the first key"
        )
    keys: dict[str, bytes] = {}
    if previous.strip():
        # The decode error carries the whole text, so it never leaves here.
        try:
            entries = json.loads(previous)
        except json.JSONDecodeError:
            entries = None
        if not isinstance(entries, dict) or not all(
            isinstance(value, str) for value in entries.values()
        ):
            raise ValueError(
                "pii_encryption_previous_keys must be a JSON object of key id to key"
            )
        for name, value in entries.items():
            if not _PII_KEY_ID.match(name):
                raise ValueError("pii_encryption_previous_keys has an invalid key id")
            keys[name] = parse_pii_key(value)
    current = parse_pii_key(key)
    if keys.get(key_id, current) != current:
        raise ValueError(
            "pii_encryption_previous_keys holds a different key under the current "
            "pii_encryption_key_id; a new key needs a new id"
        )
    keys[key_id] = current
    return keys


class Settings(BaseSettings):
    """Typed application settings, validated at startup."""

    # The app always runs in a container, and compose passes env/<app>/env.<stage> in as
    # real environment variables — which pydantic-settings reads before any file.
    # env_file is the admin file, so a host-side script (a migration, a seed) picks up
    # the same values without duplicating them. There is deliberately no `.env`
    # fallback: two places to look for config is how a value gets changed in one
    # of them and nobody can explain why the app disagrees.
    model_config = SettingsConfigDict(
        env_file="env/admin/env.dev", extra="ignore", hide_input_in_errors=True
    )

    # --- Application ---
    app_name: str = "CBPUPSIS API"
    environment: Literal["development", "staging", "production"] = "development"
    debug: bool = False
    #: Origins allowed to call this API from a browser. Never "*" in production
    #: when credentials are involved — the browser rejects that combination.
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    # --- Logging ---
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    #: JSON for machines (deployed), plain text for humans (local). Log
    #: aggregators query fields; a formatted string is not queryable.
    log_json: bool = False
    #: Service calls wrapped with ``@logged`` slower than this (ms) log at WARNING.
    log_slow_call_ms: int = Field(default=1000, ge=1)

    # --- Database (Neon) ---
    #: Pooled connection string (host contains ``-pooler``); used by the app.
    database_url: str
    #: Direct (non-pooled) connection string; used by Alembic migrations.
    #: Neon's PgBouncer runs in transaction mode, so a connection returns to the
    #: pool at each transaction boundary and session state does not survive:
    #: ``SET``, session-level advisory locks, and temporary tables are all lost.
    #: Alembic relies on those. (Protocol-level prepared statements — what
    #: asyncpg actually uses — *are* supported by the pooler, which is why the
    #: app's own traffic is fine on the pooled URL.)
    direct_database_url: str | None = None
    #: Restricted API/worker login; never the migration owner.
    audit_runtime_role: str | None = None

    # --- Connection pool ---
    #: Connections held open per worker process. The arithmetic that matters is
    #: ``workers x (pool_size + max_overflow) <= the database connection limit``
    #: — exceeded, the extra workers fail at connect time under load, which is
    #: exactly when you need them. See env.example for the worked example.
    #:
    #: 5 rather than SQLAlchemy's default of 5+10: the default is not wrong, but
    #: leaving it implicit means nobody does the multiplication until an outage.
    db_pool_size: int = 5
    #: Extra connections opened above ``db_pool_size`` under burst, closed again
    #: when returned. Counts against the database limit while open.
    db_max_overflow: int = 10
    #: Recycle a connection after this many seconds. Defends against a
    #: connection killed silently by a proxy, load balancer, or Neon idle timeout
    #: — the failure mode is a stale socket that only errors on first use.
    #: Under any infrastructure idle timeout, which is why it is well under an
    #: hour by default.
    db_pool_recycle_seconds: int = 1800

    # --- Authentication ---
    #: Secret used to sign JWTs. Required: there is deliberately no default, so
    #: a misconfigured deployment fails at startup rather than signing tokens
    #: with a value an attacker could guess from this repository.
    #:
    #: SecretStr renders as "**********" in repr() and logs, so dumping the
    #: settings object during debugging cannot leak the signing key. Read the
    #: real value with settings.jwt_secret.get_secret_value().
    jwt_secret: SecretStr
    jwt_algorithm: str = "HS256"
    #: Short by design — a leaked access token stays useful only this long.
    access_token_ttl_minutes: int = 15
    #: Long-lived but single-use: rotated on every refresh (see auth.service).
    refresh_token_ttl_days: int = 30
    #: Every role's session ends after this much inactivity, server-side.
    session_idle_timeout_minutes: int = Field(default=15, ge=1)

    # --- Sign-in MFA and lockout (every role) ---
    #: Short-lived and non-privileged: a challenge proves only that the password
    #: step completed, never that the holder may call a protected route.
    mfa_challenge_ttl_minutes: int = 5
    #: Temporary local testing only; never permits Superadmin or Student skips.
    development_mfa_skip: bool = False
    #: Failed password or MFA steps per lockout subject before a temporary lock.
    mfa_lockout_threshold: int = 5
    mfa_lockout_window_minutes: int = 15
    mfa_lockout_minutes: int = 15
    #: A dedicated production value is recommended. When omitted, a separate
    #: 256-bit sub-key is derived from JWT_SECRET so local/test setups remain
    #: operable without weakening AES-256-GCM.
    mfa_encryption_key: SecretStr | None = None
    # Stable, dedicated AES-256 key; never derived from rotating JWT credentials.
    cor_encryption_key: SecretStr | None = None

    # --- Personal data at rest (RA 10173) ---
    #: AES-256 key for personal data columns (cbpupsis_database.pii): 32 random
    #: bytes in hex or base64. Required, with no default, and never derived from
    #: another secret, so signing keys can rotate without losing personal data.
    pii_encryption_key: SecretStr
    #: Names ``pii_encryption_key`` inside every value it encrypts. A new key
    #: needs a new id.
    pii_encryption_key_id: str = "k2"
    #: JSON object of key id to key, for keys that only read: the replaced ones,
    #: and ``v1`` for rows written before this setting existed.
    pii_encryption_previous_keys: SecretStr | None = None

    webauthn_rp_id: str = "admin.cbpupsis"
    webauthn_origin: str = "https://admin.cbpupsis"

    # --- Optional, one-way Google course calendar synchronization ---
    google_calendar_enabled: bool = False
    google_calendar_client_id: str | None = None
    google_calendar_client_secret: SecretStr | None = None
    google_calendar_redirect_uri: str | None = None
    google_calendar_encryption_key: SecretStr | None = None
    google_calendar_sync_seconds: int = Field(default=300, ge=60, le=86400)

    # --- Xendit hosted payment sessions ---
    xendit_enabled: bool = False
    xendit_api_key: SecretStr | None = None
    xendit_webhook_verification_token: SecretStr | None = None
    xendit_base_url: str = "https://api.xendit.co"
    xendit_success_return_url: str = "http://localhost:3000/payments/success"
    xendit_cancel_return_url: str = "http://localhost:3000/payments/cancel"
    xendit_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    xendit_webhook_tolerance_seconds: int = Field(default=300, ge=30, le=3600)
    payment_reconciliation_pending_seconds: int = Field(default=300, ge=30)
    payment_retry_after_seconds: int = Field(default=2, ge=1, le=60)

    # --- One-time tokens (email verification, password reset) ---
    #: Verification links are low-risk and mailed once, so a day is generous
    #: enough to survive a delayed inbox without leaving the link useful for long.
    email_verification_ttl_hours: int = 24
    #: Configurable, with the story's default lifetime of 24 hours.
    password_reset_ttl_minutes: int = Field(default=1440, ge=1)
    bcrypt_rounds: int = Field(default=12, ge=12, le=16)
    #: Shared-store address limits apply equally to known and unknown addresses.
    password_reset_request_limit: int = Field(default=3, ge=1)
    password_reset_request_window_seconds: int = Field(default=3600, ge=1)

    # --- Superadmin-created accounts ---
    #: How long a system-generated temporary password can still sign in.
    temporary_password_ttl_days: int = Field(default=7, ge=1)
    #: CSV import bounds. Every row costs one bcrypt hash (about 37 ms each on 8
    #: threads at 12 rounds), so 500 rows is roughly 20 seconds of hashing in one
    #: request; 5000 would be minutes and outlive any gateway timeout.
    user_import_max_rows: int = Field(default=500, ge=1)
    user_import_max_bytes: int = Field(default=2 * 1024 * 1024, ge=1)

    # --- Outbox (durable side effects) ---
    #: How long the worker waits between claim queries when nothing wakes it.
    #: This is a FLOOR, not the primary trigger: the worker is woken by
    #: LISTEN/NOTIFY, and this interval exists so a missed notification — or a
    #: LISTEN connection silently dropped by a firewall or NAT — is noticed
    #: within a bounded time rather than never. Short values are expensive
    #: against a remote database: an empty claim query measured ~47ms against
    #: Neon, so a 1-second interval is ~68 minutes of database time per day
    #: doing nothing, and it prevents scale-to-zero entirely.
    outbox_poll_interval_seconds: float = 30.0
    #: Optional unpooled URL using the restricted runtime role, never the owner.
    outbox_listener_database_url: str | None = None
    #: Name of the worker Lambda the API invokes right after committing an
    #: outbox message (``cbpupsis_shared.outbox.nudge``). Unset means no nudge:
    #: locally the worker is woken by LISTEN/NOTIFY, and deployed the EventBridge
    #: schedule still sweeps up anything a failed nudge missed.
    outbox_worker_function_name: str | None = None
    #: Messages claimed per tick. Larger batches amortise the query; too large
    #: and one slow message delays every other in the batch.
    outbox_batch_size: int = 50
    #: Attempts before a message is dead-lettered (status ``failed``). With the
    #: backoff below this is roughly a day of retries — long enough to ride out
    #: an SES outage, short enough that a poison message stops burning attempts.
    outbox_max_attempts: int = 8
    #: First retry delay; doubles each attempt.
    outbox_backoff_base_seconds: int = 30
    #: Ceiling on the doubling. Without it the eighth retry is days away, long
    #: after anyone still wants the message delivered.
    outbox_backoff_cap_seconds: int = 3600

    # --- Retention (the pruning job) ---
    #: How long a delivered outbox message is kept. Long enough to investigate
    #: "did that notification actually go out last week?", short enough that the
    #: table does not become the largest thing in the database. The delivery
    #: receipt outlives it and is the lasting record.
    outbox_dispatched_retention_days: int = 7
    #: How long a dead-lettered message is kept. Longer, because a failed row is
    #: the only evidence of what went wrong — but not forever, or nobody ever
    #: looks and it silently becomes permanent storage.
    outbox_failed_retention_days: int = 30
    #: Receipts must outlive the messages they guard: deleting one while its
    #: message is still pending re-opens the duplicate-send window.
    delivery_receipt_retention_days: int = 60
    #: How long a read notification stays in the bell. The bell is not an
    #: archive; unread ones are never pruned regardless of age.
    notification_read_retention_days: int = 90
    #: Rows deleted per statement. Bounded because an unbounded DELETE takes a
    #: long-lived lock and can time out on exactly the table large enough to
    #: need pruning in the first place.
    retention_batch_size: int = 5000

    # --- Database backups and restores (US-ADM-001) ---
    #: The private S3 bucket cbpupsis-infra creates for the daily dumps
    #: (``cbpupsis-db-backups-<env>``). Unset locally and in tests: there is
    #: then no real storage, and the backup and restore jobs refuse to run.
    backup_bucket: str | None = None
    #: Days a backup is kept. The policy is 30 (SRS 4.4); the bucket's own
    #: lifecycle rule in cbpupsis-infra expires objects on the same schedule.
    backup_retention_days: int = Field(default=30, ge=1)
    #: Optional direct, read-only URL ``pg_dump`` reads. Without it the backup
    #: reads ``database_url``.
    backup_database_url: SecretStr | None = None
    #: The isolated database an approved restore writes into. The only place a
    #: restore target comes from, never a request. A restore is refused
    #: (RESTORE_TARGET_FORBIDDEN) when this is unset or names the same host and
    #: database as ``database_url`` or ``direct_database_url``.
    restore_database_url: SecretStr | None = None
    #: The backup worker Lambda the admin API invokes right after a restore is
    #: approved. Unset locally and in tests, where the restore is run with
    #: ``python -m cbpupsis_api_admin.backup_worker restore <backup_id>``.
    backup_worker_function_name: str | None = None

    # --- System health monitoring (US-ADM-003) ---
    #: CloudWatch namespace of the metrics the request log line and the
    #: worker's health check publish (``cbpupsis_core.metrics``).
    monitoring_namespace: str = "CBPUPSIS"
    #: Comma-separated CloudWatch log groups of the three API functions, which
    #: the error log is read from (``/aws/lambda/<function>``). Unset locally
    #: and in tests: the monitoring endpoints then answer 503.
    monitoring_log_groups: str | None = None
    #: Name prefix of the CloudWatch alarms cbpupsis-infra creates for this
    #: environment (for example ``cbpupsis-staging-``). Unset: alerts are 503.
    monitoring_alarm_prefix: str | None = None
    #: How often the scheduled worker runs its health check. Uptime is the
    #: share of the checks expected in a window that passed.
    health_check_interval_seconds: int = Field(default=60, ge=60)
    #: How long one Logs Insights query may run before the error log is 503.
    monitoring_query_timeout_seconds: float = Field(default=8.0, gt=0)

    # --- Rate limiting ---
    #: Master switch. On everywhere real traffic lands; the test suite turns it
    #: off, because one limiter shared across a session carries counters between
    #: tests and makes them order-dependent — the whole suite then fails
    #: depending on which test ran first.
    rate_limit_enabled: bool = True
    #: Where the counters live. ``memory://`` keeps them in the process, so the
    #: limit is enforced **per instance**: on Lambda every concurrent instance
    #: has its own counters, which reset on every cold start, so a caller gets
    #: the allowance many times over. Fine for local development and tests;
    #: production must use shared storage (``redis://host:6379``), and settings
    #: validation refuses to start production on ``memory://``.
    rate_limit_storage_uri: str = "memory://"
    #: Per-endpoint limits, in slowapi/limits syntax ("5/minute", "100/hour").
    #: Settings rather than literals in the decorators so an operator can retune
    #: them under an attack without a code deploy.
    #:
    #: The two that send mail on demand are strictest: each request costs money
    #: and puts a message in someone else's inbox, so an unauthenticated caller
    #: can otherwise use them to mail-bomb a third party at your domain's
    #: reputation.
    rate_limit_resend_verification: str = "3/hour"
    rate_limit_forgot_password: str = "60/minute"
    #: Credential stuffing is the threat here, not a forgetful user. Ten
    #: attempts a minute is far above what a human retyping a password needs and
    #: far below what makes an online guessing attack worthwhile.
    rate_limit_login: str = "10/minute"

    # --- Email (Resend) ---
    #: Sender of every message, on a domain verified in Resend, for example
    #: ``CBPUPSIS <no-reply@cbpupsis.org>``. Together with ``resend_api_key`` it
    #: switches on real delivery; with neither set the console sender is used,
    #: so development and tests never need a key and can never send real mail.
    email_from: str | None = None
    #: Resend API key (``re_...``) with sending access. Deployed, it comes from
    #: the app secret in Secrets Manager, never from a plain environment value.
    resend_api_key: SecretStr | None = None
    #: SMTP host of a local mail catcher (Mailpit in the compose stack). Set, it
    #: replaces both the console sender and Resend, so every message, temporary
    #: passwords and links included, lands whole in the catcher's inbox instead
    #: of a real one. Development only: settings refuse it anywhere else.
    dev_smtp_host: str | None = None
    dev_smtp_port: int = 1025
    #: Base URL of the frontend that hosts the verification and reset pages.
    #: The emailed link points here, not at the API, because a human clicks it.
    #: Now the fallback: each role's portal has its own key below.
    frontend_base_url: str = "http://localhost:3000"
    #: One portal per role. Unset, a role falls back to ``frontend_base_url``
    #: when that is configured, else to its local dev port (see
    #: :meth:`frontend_url_for`).
    frontend_base_url_student: str | None = None
    frontend_base_url_faculty: str | None = None
    frontend_base_url_admin: str | None = None
    frontend_base_url_superadmin: str | None = None

    # --- Enrollment ---
    #: Minimum regular semester load required during add/drop adjustments.
    enrollment_minimum_regular_load: Decimal = Field(default=Decimal("12.0"))

    # Count real regular semesters after publication, never elapsed fixed days.
    grade_correction_window_regular_semesters: int = Field(default=1, ge=1, le=10)
    # --- Grading & Incomplete (INC) lifecycle ---
    #: Days after submission before an uncompleted INC expires into 5.00.
    inc_completion_days: int = Field(default=365, ge=1)

    # --- Faculty evaluation (US-FORM-001) ---
    #: Fewest answers a section needs before its evaluation results are shown.
    #: Below it, results say only ``insufficientResponses`` (AC-FORM-001.8), so
    #: a small class cannot single out one student's answers.
    evaluation_min_responses: int = Field(default=5, ge=1)

    # --- Academic standing ---
    #: Inclusive deficiency percentage upper bounds for each standing tier.
    standing_warning_1_max_deficiency: Decimal = Field(default=Decimal("15.00"))
    standing_warning_2_max_deficiency: Decimal = Field(default=Decimal("30.00"))
    standing_probation_max_deficiency: Decimal = Field(default=Decimal("50.00"))
    standing_college_dropping_max_deficiency: Decimal = Field(default=Decimal("75.00"))
    standing_probation_escalation_deficiency: Decimal = Field(default=Decimal("50.00"))
    standing_unit_reduction_warning_2: int = Field(default=3, ge=0)
    standing_unit_reduction_probation: int = Field(default=6, ge=0)

    @property
    def email_enabled(self) -> bool:
        """Whether real mail is sent through Resend.

        Expressed once here so the fallback rule — no sender and key means no
        real mail — cannot be applied inconsistently.
        """
        return self.email_from is not None and self.resend_api_key is not None

    def frontend_url_for(self, role: str | None) -> str:
        """Return the base URL of the portal an emailed link for ``role`` opens.

        A role's own key wins. Without it, an explicitly set
        ``FRONTEND_BASE_URL`` wins over the dev port, so an env file written
        before the per-role keys existed keeps sending every link where it did.
        ``None`` or an unknown role (an account in no role group) gets the
        fallback.
        """
        configured = {
            "student": self.frontend_base_url_student,
            "faculty": self.frontend_base_url_faculty,
            "admin": self.frontend_base_url_admin,
            "superadmin": self.frontend_base_url_superadmin,
        }.get(role or "")
        if configured:
            return configured
        if "frontend_base_url" in self.model_fields_set:
            return self.frontend_base_url
        return DEV_FRONTEND_URLS.get(role or "", self.frontend_base_url)

    @property
    def pii_keys(self) -> dict[str, bytes]:
        """Every key personal data can be read with, by key id."""
        previous = self.pii_encryption_previous_keys
        return _pii_keyring(
            self.pii_encryption_key_id,
            self.pii_encryption_key.get_secret_value(),
            previous.get_secret_value() if previous is not None else "",
        )

    @property
    def docs_enabled(self) -> bool:
        """Whether to expose interactive API documentation.

        Development only. Docs advertise every endpoint, schema, and example in
        the app — reconnaissance you need not hand an attacker. Expressed once
        here so a new docs UI cannot be mounted past the gate by accident.
        """
        return self.environment == "development"

    @field_validator("dev_smtp_host", "email_from", "resend_api_key", mode="before")
    @classmethod
    def blank_mail_setting_is_off(cls, value: object) -> object:
        """A blank value (``EMAIL_FROM=``) means unset, so a file can switch it off."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("jwt_secret")
    @classmethod
    def reject_weak_secret(cls, value: SecretStr) -> SecretStr:
        """Reject secrets too short to resist offline brute-forcing.

        HS256 security rests entirely on this value; a 12-character secret is
        crackable, so the check runs at startup rather than being left to a
        code review that may never happen.
        """
        if len(value.get_secret_value()) < 32:
            raise ValueError(
                "jwt_secret must be at least 32 characters. "
                'Generate one with: python -c "import secrets; '
                'print(secrets.token_urlsafe(48))"'
            )
        return value

    @model_validator(mode="after")
    def check_pii_keys(self) -> Settings:
        """Refuse to start with a weak, malformed, or ambiguous PII key."""
        _ = self.pii_keys
        return self

    def development_mfa_skip_for(self, role: str) -> bool:
        return (
            self.environment == "development"
            and self.development_mfa_skip
            and role in {"admin", "faculty"}
        )

    @model_validator(mode="after")
    def keep_mfa_skip_in_development(self) -> Settings:
        if self.development_mfa_skip and self.environment != "development":
            raise ValueError("DEVELOPMENT_MFA_SKIP is for development only")
        return self

    @model_validator(mode="after")
    def validate_google_calendar(self) -> Settings:
        if not self.google_calendar_enabled:
            return self
        if not all(
            (
                self.google_calendar_client_id,
                self.google_calendar_client_secret,
                self.google_calendar_redirect_uri,
                self.google_calendar_encryption_key,
            )
        ):
            raise ValueError(
                "Google Calendar requires client, redirect and encryption settings"
            )
        try:
            key = urlsafe_b64decode(
                self.google_calendar_encryption_key.get_secret_value()
            )
            uri = urlsplit(self.google_calendar_redirect_uri)
            local = self.environment == "development" and uri.hostname in {
                "localhost",
                "127.0.0.1",
            }
            if (
                len(key) != 32
                or not uri.netloc
                or uri.query
                or uri.fragment
                or uri.username
                or uri.password
            ):
                raise ValueError
            if uri.scheme != "https" and not (local and uri.scheme == "http"):
                raise ValueError
            if self.debug:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError(
                "Google Calendar requires a 32-byte base64 key, "
                "a secure redirect URI and DEBUG=false"
            ) from None
        return self

    @model_validator(mode="after")
    def validate_xendit(self) -> Settings:
        """Require complete, HTTPS Xendit configuration when payments are on."""
        if not self.xendit_enabled:
            return self
        if not self.xendit_api_key or not self.xendit_webhook_verification_token:
            raise ValueError(
                "Xendit requires an API key and webhook verification token"
            )
        urls = (
            self.xendit_base_url,
            self.xendit_success_return_url,
            self.xendit_cancel_return_url,
        )
        for value in urls:
            parsed = urlsplit(value)
            local = self.environment == "development" and parsed.hostname in {
                "localhost",
                "127.0.0.1",
            }
            if not parsed.netloc or (parsed.scheme != "https" and not local):
                raise ValueError("Xendit URLs must use HTTPS outside development")
        return self

    @model_validator(mode="after")
    def keep_the_mail_catcher_in_development(self) -> Settings:
        """Refuse a mail catcher outside development.

        It takes precedence over Resend, so in staging or production it would
        silently swallow every real email, password resets included.
        """
        if self.dev_smtp_host is not None and self.environment != "development":
            raise ValueError(
                "dev_smtp_host is for development only; unset it in "
                f"{self.environment} and configure email_from and resend_api_key "
                "instead."
            )
        return self

    @model_validator(mode="after")
    def configure_email_completely(self) -> Settings:
        """Refuse a sender without a key, or a key without a sender.

        Either half alone would fall back to the console sender and drop every
        email, password resets included, while the app looks healthy.
        """
        if (self.email_from is None) != (self.resend_api_key is None):
            raise ValueError(
                "email_from and resend_api_key go together: set both to send "
                "through Resend, or neither for the console backend."
            )
        return self

    @model_validator(mode="after")
    def require_shared_rate_limit_storage(self) -> Settings:
        """Refuse production with per-instance rate-limit counters."""
        if self.environment == "production" and self.rate_limit_storage_uri.startswith(
            "memory://"
        ):
            raise ValueError(
                "rate_limit_storage_uri must be shared storage in production "
                "(for example redis://host:6379), not memory://: each instance "
                "would keep its own counters."
            )
        return self


class SecretsClient(Protocol):
    """The one Secrets Manager call the loader makes (a boto3 client fits)."""

    def get_secret_value(self, *, SecretId: str) -> dict[str, Any]:
        """Return the secret, with its text under ``SecretString``."""
        ...


def load_deployed_secrets(
    environ: MutableMapping[str, str] = os.environ,
    client: SecretsClient | None = None,
) -> list[str]:
    """Copy the deployed secret into the environment, before :class:`Settings` reads it.

    Deployed, secrets are not environment variables: the function is given only
    :data:`APP_SECRETS_ARN`, and anyone who can read a Lambda's configuration
    would otherwise read the database password too. This turns the secret back
    into environment variables inside the process, so :class:`Settings` stays
    the one place configuration is read and needs no AWS-specific source.

    A variable that is already set wins over the secret's copy, the same way an
    explicit value wins everywhere else in configuration.

    Fails loudly: with :data:`APP_SECRETS_ARN` set, a secret that cannot be
    fetched or parsed stops startup rather than letting the app run half
    configured. No error message ever includes a secret's value.

    Returns the names of the variables it set, never their values.
    """
    arn = environ.get(APP_SECRETS_ARN)
    if not arn:
        return []

    if client is None:
        # Imported lazily so only a deployed process, which has a secret to
        # fetch, needs boto3 and AWS credentials; tests and local runs never
        # import it (the same reasoning as the SES sender).
        import boto3  # noqa: PLC0415 - see the comment above

        client = boto3.client("secretsmanager")

    text = client.get_secret_value(SecretId=arn)["SecretString"]
    try:
        secret = json.loads(text)
    except json.JSONDecodeError:
        # `from None`: the decode error carries the whole secret text.
        raise ValueError(
            f"The secret named by {APP_SECRETS_ARN} is not JSON."
        ) from None
    if not isinstance(secret, dict) or not all(
        isinstance(value, str) for value in secret.values()
    ):
        raise ValueError(
            f"The secret named by {APP_SECRETS_ARN} must be a JSON object of "
            "string values."
        )

    loaded: list[str] = []
    for name, value in secret.items():
        if name not in environ:
            environ[name] = value
            loaded.append(name)
    return loaded


@lru_cache
def get_settings() -> Settings:
    """Return a cached :class:`Settings` instance, loading deployed secrets first."""
    load_deployed_secrets()
    return Settings()


settings = get_settings()
