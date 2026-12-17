"""Shared pytest fixtures.

Tests run against in-memory SQLite rather than Postgres so the suite needs no
running database and each test starts from a clean schema. That trade is
deliberate but not free: SQLite does not enforce every Postgres constraint
identically, so anything genuinely dialect-specific (JSONB operators, partial
indexes) deserves an integration test against a real Neon branch.

Environment defaults live in ``[tool.pytest.ini_options].env`` in pyproject.toml
(via pytest-env), because ``cbpupsis_core.config`` validates settings at import
time and must see them before collection imports any workspace package.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

# Imported for its side effect: registering every table on Base.metadata before
# create_all, the same way packages/migrations/env.py does.
from cbpupsis_database import models as _models  # noqa: F401
from cbpupsis_database.base import Base
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth import service as auth_service
from cbpupsis_shared.domains.auth.security import hash_password
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.notifications.constants import NOTIFICATION_TYPES
from cbpupsis_shared.domains.users import service as users_service
from main import app


@pytest.fixture
async def db() -> AsyncGenerator[AsyncSession, None]:
    """Yield a session against a fresh in-memory database.

    ``StaticPool`` keeps every connection pointed at the same in-memory
    database; without it each connection would get its own empty one.
    """
    from sqlalchemy.pool import StaticPool

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    async with session_factory() as session:
        yield session

    await engine.dispose()


@pytest.fixture
async def client(db: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    """Yield an HTTP client bound to the app, sharing the test's session."""
    app.dependency_overrides[get_db] = lambda: db
    previous_observer = app.state.rate_limit_observer

    async def _observe_rate_limit(request):
        from cbpupsis_core.middleware import client_ip

        if request.url.path.endswith("/auth/forgot-password"):
            await auth_service.record_request_refusal(db, client_ip(request))

    app.state.rate_limit_observer = _observe_rate_limit
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as ac:
        yield ac
    app.dependency_overrides.clear()
    app.state.rate_limit_observer = previous_observer


@pytest.fixture
async def addressless_client(client: AsyncClient) -> AsyncGenerator[AsyncClient, None]:
    """A client whose requests carry no usable address (no IP peer, no header).

    Built on ``client`` so it shares that fixture's overrides and session.
    """
    transport = ASGITransport(app=app, client=("unix-socket", 0))
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
async def grant(db: AsyncSession):
    """Return a helper that grants a user one permission via a group.

    Exercises the real IAM path (permission -> policy -> group -> user) rather
    than inserting a shortcut row, so tests fail if that path breaks.
    """

    async def _grant(user_id: uuid.UUID, action: str) -> None:
        if await users_service.get_active_user(db, user_id) is None:
            user = users_service.stage_new_user(
                db,
                email=f"fixture-{user_id}@example.com",
                password_hash=hash_password("a-long-enough-password"),
            )
            user.id = user_id
            await db.commit()
        permission = await iam_service.create_permission(db, action=action)
        policy = await iam_service.create_policy(
            db, name=f"policy-{action}", permission_actions=[action]
        )
        group = await iam_service.create_group(db, name=f"group-{action}")
        await iam_service.attach_policy_to_group(db, group.id, policy.id)
        await iam_service.add_user_to_group(db, user_id, group.id)
        assert permission.id is not None

    return _grant


@pytest.fixture
def make_user(db: AsyncSession):
    """Return a helper that creates a user through the auth service.

    The console path, not a hand-built ORM row: a fixture that inserted
    directly would keep passing if account creation broke.

    Lives here rather than in one domain's tests because every domain's
    repository tests need a user to hang rows off: items need an owner, IAM
    needs a member, auth needs a token subject.
    """

    async def _make_user(email: str):
        return await auth_service.create_console_account(
            db, email=email, password="a-long-enough-password"
        )

    return _make_user


@pytest.fixture
def console_account(db: AsyncSession):
    """Return a helper that creates an unverified account, as signup once did.

    Public registration is gone; tests that need a fresh, unverified account
    with a verification link queued create it through the console path and get
    back the fields the old signup response carried.
    """

    async def _console_account(
        email: str,
        password: str = "a-long-enough-password",
        full_name: str | None = None,
    ) -> dict[str, object]:
        user = await auth_service.create_console_account(
            db, email=email, password=password, full_name=full_name
        )
        return {
            "id": str(user.id),
            "email": user.email,
            "full_name": user.full_name,
            "email_verified_at": user.email_verified_at,
        }

    return _console_account


@pytest.fixture
def drain_outbox(db: AsyncSession):
    """Return a helper that delivers every pending outbox message, synchronously.

    The test-suite stand-in for the worker loop. It drives the **real**
    claim-and-dispatch path, so a test proves the production code rather than a
    parallel implementation of it — only the session and the handler's session
    are substituted, because the worker's own would reach an engine this suite
    cannot see.

    Needed wherever a side effect moved from "awaited inline in the request" to
    "staged durably and delivered later": the boundary is real in production, so
    making it explicit in the test is honest rather than inconvenient.
    """

    async def _drain() -> int:
        from cbpupsis_shared import worker
        from cbpupsis_shared.domains.auth import delivery
        from cbpupsis_shared.domains.notifications import handlers, student_emails

        async def _queue_student_email(event, *, message_id):
            await student_emails.queue_email_on(db, event, message_id=message_id)

        async def _student_email(event, *, message_id):
            await student_emails.deliver_email_on(db, event, message_id=message_id)

        async def _handle(event, *, message_id):
            await handlers.deliver_event_on(db, event, message_id=message_id)

        async def _reset_email(event, *, message_id):
            await delivery.deliver_reset_email_on(db, event, message_id=message_id)

        async def _verification_email(event, *, message_id):
            await delivery.deliver_verification_email_on(
                db, event, message_id=message_id
            )

        async def _temporary_password_email(event, *, message_id):
            await delivery.deliver_temporary_password_email_on(
                db, event, message_id=message_id
            )

        previous = dict(worker.HANDLERS)
        worker.HANDLERS.clear()
        worker.register_handler("auth.password_reset_email", _reset_email)
        worker.register_handler("auth.verification_email", _verification_email)
        worker.register_handler(
            auth_service.TEMPORARY_PASSWORD_EVENT, _temporary_password_email
        )
        for name in NOTIFICATION_TYPES:
            worker.register_handler(name, _handle)
        for name in student_emails.SOURCE_EVENTS:
            worker.register_handler(name, _queue_student_email)
        for name in student_emails.EMAIL_EVENTS:
            worker.register_handler(name, _student_email)
        try:
            # A source event can stage a follow-up message (a student email),
            # which the worker claims on its next poll. A few rounds settle it.
            total = 0
            for _ in range(5):
                processed = await worker.process_batch(db)
                if not processed:
                    break
                total += processed
            return total
        finally:
            worker.HANDLERS.clear()
            worker.HANDLERS.update(previous)

    return _drain


@pytest.fixture
def sent_emails(monkeypatch) -> list[dict[str, str]]:
    """Capture outbound email instead of sending it, and expose what was sent.

    Patches ``send_email`` where the auth service *looked it up*, not where it
    is defined: the service imported the name at module load, so patching
    ``cbpupsis_core.emails.send_email`` would leave that binding untouched.

    Tests use this to read the one-time token out of the message body, which is
    the only place it exists — by design, since only a digest is stored.
    """
    captured: list[dict[str, str]] = []

    async def _capture(*, to: str, subject: str, body: str) -> bool:
        captured.append({"to": to, "subject": subject, "body": body})
        return True

    # Every link and notice is delivered by a durable handler, so a test reads
    # mail only after ``drain_outbox``. Patch each lookup site without
    # auto-draining jobs.
    monkeypatch.setattr("cbpupsis_shared.domains.auth.delivery.send_email", _capture)
    monkeypatch.setattr(
        "cbpupsis_shared.domains.notifications.channels.send_email", _capture
    )
    monkeypatch.setattr(
        "cbpupsis_shared.domains.notifications.student_emails.send_email", _capture
    )
    return captured


def token_from_email(email: dict[str, str]) -> str:
    """Extract the one-time token from a captured message body."""
    return email["body"].split("token=")[1].split("\n")[0].strip()


@pytest.fixture
async def registered_user(client: AsyncClient, db: AsyncSession) -> dict[str, str]:
    """Create a **verified** user and return their credentials plus id.

    Created through the auth service's console path, with a password of the
    test's choosing and no forced change: public registration is gone, and a
    Superadmin-created account would hold a temporary password instead.

    The email is marked verified because login requires it: an unverified
    account is refused with 403, so a fixture that skipped this step would hand
    every downstream test an account that cannot log in. The mailed-token path
    is exercised on its own in ``tests/domains/auth/test_email_flows.py``.

    Tests that specifically need an *unverified* account create one with
    ``console_account`` rather than using this fixture.
    """
    payload = {
        "email": "user@example.com",
        "password": "correct-horse-battery-staple",
        "full_name": "Test User",
    }
    user = await auth_service.create_console_account(db, **payload)
    await users_service.mark_email_verified(db, user.id)
    return {**payload, "id": str(user.id)}


@pytest.fixture
async def auth_headers(
    client: AsyncClient, registered_user: dict[str, str]
) -> dict[str, str]:
    """Return Authorization headers for the registered user."""
    response = await client.post(
        "/api/v1/auth/login",
        json={
            "email": registered_user["email"],
            "password": registered_user["password"],
        },
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
async def superadmin_tokens(client, db, registered_user):
    """Exercise the real password/enrollment flow for management endpoint tests."""
    from datetime import UTC, datetime
    from urllib.parse import parse_qs, urlsplit

    from sqlalchemy import select

    from cbpupsis_database.models.iam import Group
    from cbpupsis_shared.domains.auth.security import totp_at
    from cbpupsis_shared.domains.iam.constants import SUPERADMIN_GROUP

    group = await db.scalar(select(Group).where(Group.name == SUPERADMIN_GROUP))
    if group is None:
        group = await iam_service.create_group(db, name=SUPERADMIN_GROUP)
    await iam_service.add_user_to_group(db, uuid.UUID(registered_user["id"]), group.id)
    response = await client.post(
        "/api/v1/auth/superadmin/login",
        json={
            "email": registered_user["email"],
            "password": registered_user["password"],
        },
    )
    assert response.status_code == 200, response.text
    challenge = response.json()["challenge_token"]
    response = await client.post(
        "/api/v1/auth/superadmin/mfa/totp/enroll", json={"challenge_token": challenge}
    )
    assert response.status_code == 200, response.text
    secret = parse_qs(urlsplit(response.json()["provisioning_uri"]).query)["secret"][0]
    response = await client.post(
        "/api/v1/auth/superadmin/mfa/totp/confirm",
        json={
            "challenge_token": challenge,
            "code": totp_at(secret, int(datetime.now(UTC).timestamp()) // 30),
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def superadmin_headers(superadmin_tokens):
    return {"Authorization": f"Bearer {superadmin_tokens['access_token']}"}


def temporary_password_from(email: dict[str, str]) -> str:
    """Extract the temporary password from a captured welcome email."""
    return email["body"].split("temporary password:\n\n")[1].split("\n")[0].strip()


@pytest.fixture
async def role_groups(db: AsyncSession) -> None:
    """Create the groups seed_iam gives each account role, if missing."""
    from cbpupsis_shared.domains.iam.constants import (
        ADMIN_GROUP,
        ADVISOR_GROUP,
        CHAIR_GROUP,
        DEAN_GROUP,
        FACULTY_GROUP,
        FINANCE_GROUP,
        REGISTRAR_GROUP,
        STUDENT_GROUP,
    )

    existing = {group.name for group in (await iam_service.list_groups(db)).items}
    for name in (
        STUDENT_GROUP,
        FACULTY_GROUP,
        ADMIN_GROUP,
        ADVISOR_GROUP,
        CHAIR_GROUP,
        DEAN_GROUP,
        REGISTRAR_GROUP,
        FINANCE_GROUP,
    ):
        if name not in existing:
            await iam_service.create_group(db, name=name)


@pytest.fixture
async def active_program(db: AsyncSession):
    """One active degree program; the curriculum domain has no write path yet."""
    from decimal import Decimal

    from cbpupsis_database.models.curriculum import Program

    program = Program(
        code="BSCS",
        name="Bachelor of Science in Computer Science",
        department="Computer Science",
        total_units_required=Decimal("150.0"),
    )
    db.add(program)
    await db.commit()
    return program
