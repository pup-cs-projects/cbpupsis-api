"""Bodies for the account and security emails this application sends.

Kept apart from :mod:`cbpupsis_core.emails.sender` so that module stays about
transport, and so changing wording never risks touching send logic. Plain text
only: it renders everywhere, cannot carry a tracking pixel, and needs no
sanitising. The shared shape (subject prefix, greeting, "- Label: value"
details, sign-off) lives in :mod:`cbpupsis_core.emails.layout`.

Every link points at the *frontend*, not the API. A human clicks these, and the
page behind them collects the token and POSTs it to the API: a link that hit the
API directly would have to be a GET, and a GET that consumes a one-time token is
triggered by any mail client that prefetches links.

Tokens are escaped with ``safe=""`` so that ``/``, ``+`` and ``=`` are encoded
too. ``token_urlsafe`` does not emit those today, but relying on that couples
these templates to the generator's alphabet: if it ever changes, an unescaped
character would silently truncate the token at the receiving end.

Each role has its own portal, so every message that links somewhere takes the
account's ``role`` and links to the portal ``settings.frontend_url_for`` names.

Every duration is read from the setting that enforces it (lockout, reset link,
temporary password), so the wording cannot promise something the system does
not do. There is no "lock my account" or "freeze account" feature: a security
notice tells the owner to reset their password and to email ICTO.
"""

from __future__ import annotations

from datetime import datetime
from urllib.parse import quote

from cbpupsis_core.config import settings
from cbpupsis_core.emails import layout

VERIFICATION_SUBJECT = layout.subject("Verify Your Email Address")
PASSWORD_RESET_SUBJECT = layout.subject("Reset Your Password")
PASSWORD_CHANGED_SUBJECT = layout.subject(
    "Security Notice: Your Password Has Been Changed"
)
WELCOME_SUBJECT = layout.subject("Welcome to PUP: Activate Your Account")
MFA_ENABLED_SUBJECT = layout.subject(
    "Security Update: Two-Factor Authentication Enabled"
)

#: Roles whose portal requires two-factor authentication at first sign-in.
MFA_ROLES = frozenset({"faculty", "admin", "superadmin"})


def _forgot_password_link(role: str | None) -> str:
    return f"{settings.frontend_url_for(role).rstrip('/')}/forgot-password"


def _secure_account(role: str | None) -> str:
    """The "Didn't do this?" advice: reset, then tell ICTO. No freeze link."""
    return (
        layout.link("Reset your password right away", _forgot_password_link(role))
        + f"\n\nThen email {layout.SUPPORT_EMAIL} so ICTO can help secure your "
        "account."
    )


def verification_email(
    token: str, *, role: str | None, name: str | None = None
) -> tuple[str, str]:
    """Return (subject, body) for an email-verification message."""
    base = settings.frontend_url_for(role)
    link = f"{base}/verify-email?token={quote(token, safe='')}"
    hours = settings.email_verification_ttl_hours
    body = layout.compose(
        name,
        "Please confirm the email address for your CBPUPSIS account.",
        layout.link("Verify my email address", link),
        "Security note:\n"
        + layout.details(
            [
                ("Link valid for", layout.duration(hours * 60)),
                ("Use", "the link works only once"),
            ]
        ),
        "Didn't expect this email?\nYou can safely ignore it. Nothing changes "
        "until the link is opened.",
        sign_off=layout.ICTO,
    )
    return VERIFICATION_SUBJECT, body


def password_reset_email(
    token: str,
    *,
    role: str | None,
    expires_at: datetime | None = None,
    name: str | None = None,
) -> tuple[str, str]:
    """Return (subject, body) for a password-reset message."""
    base = settings.frontend_url_for(role)
    link = f"{base}/reset-password?token={quote(token, safe='')}"
    valid_for = layout.duration(settings.password_reset_ttl_minutes)
    body = layout.compose(
        name,
        "We received a request to reset the password for your CBPUPSIS account.",
        layout.link("Reset my password", link),
        "Security note:\n"
        + layout.details(
            [
                ("Link valid for", valid_for),
                (
                    "Expires",
                    layout.manila_time(expires_at) if expires_at else None,
                ),
                ("Use", "the link works only once"),
            ]
        ),
        "Didn't request a password reset?\nYou can safely ignore this email. "
        "Your current password has not changed.",
        sign_off=layout.ICTO,
    )
    return PASSWORD_RESET_SUBJECT, body


def password_changed_email(
    *,
    name: str | None = None,
    role: str | None = None,
    changed_at: datetime | None = None,
) -> tuple[str, str]:
    """Return (subject, body) for the notice sent after a password change.

    Carries no token: its only job is to tell the account owner that a change
    happened, which is how a victim finds out about an account takeover they
    did not perform. Both a reset and a change revoke every refresh token
    (``stage_revoke_all_for_user``), so "other sessions were signed out" is
    true of both.
    """
    when = f" on {layout.manila_time(changed_at)}" if changed_at else ""
    body = layout.compose(
        name,
        "This is a confirmation that the password for your CBPUPSIS account "
        f"was changed{when}.",
        "For your security, every other signed-in session on phones, laptops, "
        "and campus computers has been signed out. You can now sign in with "
        "your new password.",
        "Didn't change your password?\nSomeone else may have access to your "
        "account.\n\n" + _secure_account(role),
        sign_off=layout.ICTO,
    )
    return PASSWORD_CHANGED_SUBJECT, body


def account_locked_subject() -> str:
    """Subject for the lockout alert, naming the configured lock length."""
    return layout.subject(
        "Account Temporarily Locked for "
        f"{layout.duration(settings.mfa_lockout_minutes).title()}",
        prefix=layout.ALERT_PREFIX,
    )


def account_locked_email(
    *,
    name: str | None = None,
    role: str | None = None,
    locked_until: datetime | None = None,
) -> tuple[str, str]:
    """Return (subject, body) for the notice sent when sign-in locks.

    A completed password reset clears the lock (``reset_password`` deletes the
    lockout row), so offering it as the way to unlock early is true.
    """
    lock = layout.duration(settings.mfa_lockout_minutes)
    window = layout.duration(settings.mfa_lockout_window_minutes)
    unlock = (
        f"your account unlocks automatically at {layout.manila_time(locked_until)}."
        if locked_until
        else "your account unlocks automatically."
    )
    body = layout.compose(
        name,
        "To protect your personal data from password-guessing attacks, your "
        f"CBPUPSIS account has been temporarily locked for {lock}.",
        "Why did this happen?\nThe system detected "
        f"{settings.mfa_lockout_threshold} failed sign-in attempts within "
        f"{window}.",
        "How to unlock:\n"
        f"1. Wait {lock}: {unlock}\n"
        "2. Or reset your password now. A completed reset removes the lock "
        "right away.\n\n"
        + layout.link("Reset my password", _forgot_password_link(role)),
        "Didn't try to sign in?\nSomeone may be trying to guess your password. "
        "Reset your password as soon as possible, then email "
        f"{layout.SUPPORT_EMAIL} so ICTO can help secure your account.",
        sign_off=layout.ICTO,
    )
    return account_locked_subject(), body


def mfa_enabled_email(
    *,
    name: str | None = None,
    role: str | None = None,
    method: str | None = None,
) -> tuple[str, str]:
    """Return (subject, body) for the notice sent when MFA enrollment finishes.

    ``method`` is ``"totp"`` (authenticator app) or ``"webauthn"`` (security
    key). Recovery codes are issued only on some portals, so the reminder about
    them is conditional.
    """
    factor = (
        "your registered security key"
        if method == "webauthn"
        else "a 6-digit code from your authenticator app"
    )
    body = layout.compose(
        name,
        "Two-factor authentication (MFA) is now active on your CBPUPSIS account.",
        "What this means:\nFrom now on, signing in to CBPUPSIS needs both your "
        f"password and {factor}. This keeps your account safe from "
        "unauthorized sign-ins.",
        "Important reminder:\nIf you were shown recovery codes during setup, "
        "keep them in a safe place. Each code works once, and you will need "
        "one if you lose access to your phone or security key.",
        "Didn't do this?\nIf you did not turn on two-factor authentication, "
        "someone else may have access to your account.\n\n" + _secure_account(role),
        sign_off=layout.ICTO,
    )
    return MFA_ENABLED_SUBJECT, body


def welcome_email(
    temporary_password: str,
    *,
    role: str | None,
    expires_at: datetime,
    name: str | None = None,
) -> tuple[str, str]:
    """Return (subject, body) for a new account's temporary password.

    The one message that carries a password. It names no identifier beyond
    the address it is sent to (no student number or employee id), so the
    email alone is not a complete credential. The password stops working at
    the expiry or as soon as the user sets their own.
    """
    portal = settings.frontend_url_for(role)
    setup = (
        "choose your own password and set up two-factor authentication (MFA)"
        if role in MFA_ROLES
        else "choose your own password"
    )
    body = layout.compose(
        name,
        "Welcome to the Polytechnic University of the Philippines! Your official "
        "CBPUPSIS account is ready.",
        "Your account details:\n"
        + layout.details(
            [
                ("Temporary password", temporary_password),
                ("Temporary password expires", layout.manila_time(expires_at)),
            ]
        ),
        layout.link(f"Sign in here, then {setup}", portal),
        "Remember: never share your password with anyone. PUP staff will never "
        "ask for your password.\n\nIf you were not expecting this account, "
        f"email {layout.SUPPORT_EMAIL}.",
        sign_off=layout.REGISTRAR,
    )
    return WELCOME_SUBJECT, body
