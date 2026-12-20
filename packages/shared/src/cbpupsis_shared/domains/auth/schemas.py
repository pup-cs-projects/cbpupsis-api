"""Pydantic schemas (DTOs) for the auth domain."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
)

from cbpupsis_shared.domains.auth.constants import (
    FORGOT_PASSWORD_SUCCESS_MESSAGE,
    ONE_TIME_TOKEN_MAX_LENGTH,
    PASSWORD_MAX_LENGTH,
    PASSWORD_MIN_LENGTH,
    PASSWORD_REQUIRED_RULES,
)


class LoginRequest(BaseModel):
    """Payload for exchanging credentials for tokens."""

    model_config = ConfigDict(extra="forbid")

    email: EmailStr
    password: str = Field(max_length=PASSWORD_MAX_LENGTH)


class RefreshRequest(BaseModel):
    """Payload for exchanging a refresh token for a new token pair."""

    model_config = ConfigDict(extra="forbid")

    refresh_token: str


class TokenPair(BaseModel):
    """An access/refresh token pair, as returned by login and refresh."""

    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    password_change_required: bool = Field(
        serialization_alias="passwordChangeRequired",
        description="The account holds a temporary password; only "
        "POST /auth/change-password and the session routes are open to it.",
    )
    idle_timeout_seconds: int = Field(
        serialization_alias="idleTimeoutSeconds",
        description="Seconds without a request after which the session ends.",
    )


class ChangedPasswordTokenPair(TokenPair):
    """The replacement pair a password change returns."""

    #: ``None`` only for a session opened by the email sign-in, which has no role.
    role: str | None
    expires_in: int = Field(serialization_alias="expiresIn")


class TotpEnrollment(BaseModel):
    """A pending TOTP seed and the otpauth URI an authenticator app scans."""

    secret: str
    provisioning_uri: str


class WebAuthnFactor(BaseModel):
    """An enrolled hardware key, decrypted for verifying an assertion.

    Internal to the sign-in flows; never returned by an endpoint.
    """

    credential_id: str
    public_key: str
    sign_count: int


@dataclass(frozen=True)
class Challenge[P]:
    """A live, bound MFA challenge and the role profile it was checked against.

    Internal to the role sign-in flows; never returned by an endpoint. A
    dataclass, not a model, because ``profile`` is whatever the role loads.
    """

    claims: dict[str, Any]
    user_id: uuid.UUID
    profile: P


class CurrentUserRead(BaseModel):
    """The authenticated principal, as returned by /whoami."""

    id: uuid.UUID
    email: EmailStr


class VerifyEmailRequest(BaseModel):
    """Payload for redeeming an email-verification token."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(max_length=ONE_TIME_TOKEN_MAX_LENGTH)


class ResendVerificationRequest(BaseModel):
    """Payload for requesting a fresh verification email.

    Takes an email rather than requiring authentication, so a user who cannot
    finish signup on the device they registered on is not locked out of the
    flow. Like forgot-password, the response is identical whether or not the
    address exists.
    """

    model_config = ConfigDict(extra="forbid")

    email: EmailStr


class ForgotPasswordRequest(BaseModel):
    """Payload for requesting a password-reset email."""

    model_config = ConfigDict(extra="forbid")

    identifier: Any = Field(
        json_schema_extra={"type": "string"},
        description="Email address, student number, or employee ID.",
    )


class ForgotPasswordResponse(BaseModel):
    """Uniform response for a password-reset request."""

    message: str = FORGOT_PASSWORD_SUCCESS_MESSAGE


class ResetPasswordRequest(BaseModel):
    """Payload for redeeming a reset token and setting a new password."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(max_length=ONE_TIME_TOKEN_MAX_LENGTH)
    new_password: str


class ResetPasswordResponse(BaseModel):
    """Response payload for a successful password reset."""

    model_config = ConfigDict(populate_by_name=True)

    sessions_revoked: int = Field(
        alias="sessionsRevoked", serialization_alias="sessionsRevoked"
    )


class ChangePasswordRequest(BaseModel):
    """Payload for an authenticated password change.

    The current password is required even though the caller holds a valid access
    token: without it, a stolen token could be used to lock the real owner out
    by changing the credential.
    """

    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(max_length=PASSWORD_MAX_LENGTH)
    new_password: str = Field(max_length=PASSWORD_MAX_LENGTH)


class VerifyResetTokenRequest(BaseModel):
    """Non-consuming check on the reset endpoint before displaying the form."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(max_length=ONE_TIME_TOKEN_MAX_LENGTH)
    verify_only: Literal[True]


class PasswordPolicyResponse(BaseModel):
    """Password complexity requirements enforced by reset and password change."""

    minimumLength: int = PASSWORD_MIN_LENGTH
    requiredRules: list[str] = Field(
        default_factory=lambda: list(PASSWORD_REQUIRED_RULES)
    )


class ResetTokenVerificationResponse(PasswordPolicyResponse):
    """Policy information for a valid reset link; does not consume the token."""

    valid: bool = True
