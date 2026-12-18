"""US-103 acceptance checks: Admin password step, MFA, and scoped session."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from webauthn.helpers.exceptions import InvalidRegistrationResponse

from cbpupsis_api_admin.domains.admin_auth import security
from cbpupsis_api_admin.domains.admin_auth import service as admin_service
from cbpupsis_database.models.audit import AuthAuditLog
from cbpupsis_database.models.auth import MfaType, UserActiveSession
from cbpupsis_shared.domains.auth.repository import get_mfa_credential
from cbpupsis_shared.domains.auth.security import totp_at
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import ADMIN_GROUP
from cbpupsis_shared.domains.users.constants import AdminPosition

AUTH = "/api/v1/auth"


@pytest.fixture
async def admin_user(
    client: AsyncClient, db: AsyncSession, registered_user: dict[str, str]
) -> dict[str, str]:
    group = await iam_service.create_group(db, name=ADMIN_GROUP)
    user_id = uuid.UUID(registered_user["id"])
    await iam_service.add_user_to_group(db, user_id, group.id)
    await admin_service.configure_admin_profile(
        db, user_id=user_id, position=AdminPosition.registrar
    )
    return {**registered_user, "admin_group_id": str(group.id)}


async def _challenge(client: AsyncClient, admin_user: dict[str, str]) -> dict:
    response = await client.post(
        f"{AUTH}/admin/login",
        json={"email": admin_user["email"], "password": admin_user["password"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _totp_pair(client: AsyncClient, challenge_token: str) -> tuple[dict, str]:
    enrolled = await client.post(
        f"{AUTH}/admin/mfa/totp/enroll", json={"challenge_token": challenge_token}
    )
    assert enrolled.status_code == 200, enrolled.text
    secret = enrolled.json()["secret"]
    code = totp_at(secret, int(datetime.now(UTC).timestamp()) // 30)
    confirmed = await client.post(
        f"{AUTH}/admin/mfa/totp/confirm",
        json={"challenge_token": challenge_token, "code": code},
    )
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json(), code


async def test_ac_103_1_password_issues_only_a_challenge(
    client: AsyncClient, admin_user: dict[str, str]
) -> None:
    challenge = await _challenge(client, admin_user)
    assert challenge["mfa_required"] is True
    assert challenge["enrollment_required"] is True
    assert "access_token" not in challenge
    assert "refresh_token" not in challenge

    refused = await client.get(
        "/api/v1/admin/me",
        headers={"Authorization": f"Bearer {challenge['challenge_token']}"},
    )
    assert refused.status_code == 403
    assert refused.json()["code"] == "AUTH_MFA_ENROLLMENT_REQUIRED"

    password_only = await client.post(
        f"{AUTH}/login",
        json={"email": admin_user["email"], "password": admin_user["password"]},
    )
    assert password_only.status_code == 401


@pytest.mark.parametrize("enrolled", [False, True])
async def test_development_skip_admin_login_refresh_and_disable(
    client, db, admin_user, monkeypatch, enrolled
):
    from cbpupsis_core.config import settings
    from cbpupsis_database.models.audit import AuditEntry, AuthAuditLog
    from cbpupsis_database.models.auth import MfaType
    from cbpupsis_shared.domains.auth.security import decode_token

    uid = uuid.UUID(admin_user["id"])
    original_secret = None
    if enrolled:
        challenge = await _challenge(client, admin_user)
        await _totp_pair(client, challenge["challenge_token"])
        original_secret = (
            await get_mfa_credential(db, user_id=uid, mfa_type=MfaType.totp)
        ).totp_secret
    monkeypatch.setattr(settings, "development_mfa_skip", True)
    pair = await _challenge(client, admin_user)
    assert "challenge_token" not in pair
    assert pair["position"] == "registrar"
    assert any(cookie.name == "refresh_token" for cookie in client.cookies.jar)
    headers = {"Authorization": f"Bearer {pair['access_token']}"}
    assert (await client.get("/api/v1/admin/me", headers=headers)).status_code == 200
    for kind in ("access", "refresh"):
        claims = decode_token(pair[f"{kind}_token"], kind)
        assert claims["mfa"] is False
        assert claims["development_mfa_skipped"] is True
    audit = await db.scalar(
        select(AuditEntry).where(AuditEntry.action == "auth.development_mfa_skipped")
    )
    assert audit.actor_id == uid
    assert audit.new_state == {"role": "admin", "mfa": False}
    attempts = (await db.scalars(select(AuthAuditLog))).all()
    assert attempts[-1].success and attempts[-1].mfa_used is False
    credential = await get_mfa_credential(db, user_id=uid, mfa_type=MfaType.totp)
    assert (credential.totp_secret if credential else None) == original_secret
    refreshed = await client.post(
        f"{AUTH}/admin/refresh", json={"refresh_token": pair["refresh_token"]}
    )
    assert refreshed.status_code == 200, refreshed.text
    rotated = refreshed.json()
    assert decode_token(rotated["access_token"], "access")["mfa"] is False
    assert decode_token(rotated["refresh_token"], "refresh")["development_mfa_skipped"]
    monkeypatch.setattr(settings, "development_mfa_skip", False)
    for path in ("/api/v1/admin/me", "/api/v1/users/me"):
        denied = await client.get(path, headers=headers)
        assert denied.status_code == 401, denied.text
    denied = await client.post(
        f"{AUTH}/admin/refresh", json={"refresh_token": rotated["refresh_token"]}
    )
    assert denied.status_code == 401
    restored = await _challenge(client, admin_user)
    assert restored["mfa_required"] is True
    assert restored["enrollment_required"] is not enrolled


async def test_development_skip_admin_still_requires_password_and_role(
    client, admin_user, monkeypatch, db
):
    from cbpupsis_core.config import settings
    from cbpupsis_database.models.audit import AuditEntry

    monkeypatch.setattr(settings, "development_mfa_skip", True)
    wrong = await client.post(
        f"{AUTH}/admin/login",
        json={"email": admin_user["email"], "password": "wrong"},
    )
    assert wrong.status_code == 401
    await iam_service.remove_user_from_group(
        db, uuid.UUID(admin_user["id"]), int(admin_user["admin_group_id"])
    )
    refused = await client.post(
        f"{AUTH}/admin/login",
        json={"email": admin_user["email"], "password": admin_user["password"]},
    )
    assert refused.status_code == 401
    assert not await db.scalar(
        select(AuditEntry).where(AuditEntry.action == "auth.development_mfa_skipped")
    )


async def test_development_skip_admin_refuses_concurrent_credential_reset(
    client, db, admin_user, monkeypatch
):
    from cbpupsis_core.config import settings
    from cbpupsis_database.models.users import User
    from cbpupsis_shared.domains.users import client as users_client

    original = users_client.get_email_sign_in

    async def read_then_reset(session, email):
        subject = await original(session, email)
        user = await session.get(User, subject.user_id)
        user.session_version += 1
        await session.commit()
        return subject

    monkeypatch.setattr(settings, "development_mfa_skip", True)
    monkeypatch.setattr(users_client, "get_email_sign_in", read_then_reset)
    response = await client.post(
        f"{AUTH}/admin/login",
        json={"email": admin_user["email"], "password": admin_user["password"]},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "AUTH_SESSION_EXPIRED"


async def test_development_skip_admin_still_enforces_lockout(
    client, admin_user, monkeypatch
):
    from cbpupsis_core.config import settings

    monkeypatch.setattr(settings, "development_mfa_skip", True)
    payload = {"email": admin_user["email"], "password": "wrong"}
    for _ in range(4):
        assert (
            await client.post(f"{AUTH}/admin/login", json=payload)
        ).status_code == 401
    assert (await client.post(f"{AUTH}/admin/login", json=payload)).status_code == 423
    payload["password"] = admin_user["password"]
    assert (await client.post(f"{AUTH}/admin/login", json=payload)).status_code == 423


async def test_ac_103_2_6_totp_enrollment_and_replay(
    client: AsyncClient, admin_user: dict[str, str]
) -> None:
    challenge = await _challenge(client, admin_user)
    pair, used_code = await _totp_pair(client, challenge["challenge_token"])
    assert pair["role"] == "admin"
    assert pair["position"] == "registrar"

    me = await client.get(
        "/api/v1/admin/me",
        headers={"Authorization": f"Bearer {pair['access_token']}"},
    )
    assert me.status_code == 200
    assert me.json()["role"] == "admin"

    next_challenge = await _challenge(client, admin_user)
    assert next_challenge["enrollment_required"] is False
    replay = await client.post(
        f"{AUTH}/admin/mfa/verify",
        json={"challenge_token": next_challenge["challenge_token"], "code": used_code},
    )
    assert replay.status_code == 401
    assert replay.json()["code"] == "AUTH_MFA_CODE_REUSED"


async def test_ac_103_2_6_first_time_webauthn_enrollment_and_sign_in(
    client: AsyncClient,
    db: AsyncSession,
    admin_user: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    challenge = await _challenge(client, admin_user)
    options = await client.post(
        f"{AUTH}/admin/mfa/webauthn/enroll",
        json={"challenge_token": challenge["challenge_token"]},
    )
    assert options.status_code == 200, options.text
    public_key = options.json()["public_key"]
    assert public_key["challenge"] == challenge["webauthn_challenge"]
    assert public_key["rp"]["id"] == challenge["webauthn_rp_id"]

    monkeypatch.setattr(
        admin_service,
        "verify_webauthn_registration",
        lambda **_kwargs: ("AQID", "BAUG", 0),
    )
    confirmed = await client.post(
        f"{AUTH}/admin/mfa/webauthn/confirm",
        json={
            "challenge_token": challenge["challenge_token"],
            "credential": {"id": "AQID"},
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["role"] == "admin"

    stored = await get_mfa_credential(
        db, user_id=uuid.UUID(admin_user["id"]), mfa_type=MfaType.webauthn
    )
    assert stored is not None and stored.is_enrolled
    assert stored.credential_id != "AQID"
    assert stored.public_key != "BAUG"

    next_challenge = await _challenge(client, admin_user)
    assert next_challenge["methods"] == ["webauthn"]
    assert next_challenge["webauthn_credential_id"] == "AQID"
    monkeypatch.setattr(admin_service, "verify_webauthn_assertion", lambda **_kwargs: 1)
    verified = await client.post(
        f"{AUTH}/admin/mfa/verify",
        json={
            "challenge_token": next_challenge["challenge_token"],
            "assertion": {"id": "AQID"},
        },
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["role"] == "admin"


async def test_ac_103_5_invalid_webauthn_registration_locks_on_fifth_failure(
    client: AsyncClient,
    admin_user: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Every role answers 423 on the 5th failure in the window, not the 6th."""
    challenge = await _challenge(client, admin_user)
    monkeypatch.setattr(
        admin_service, "verify_webauthn_registration", lambda **_kwargs: None
    )
    for _ in range(4):
        refused = await client.post(
            f"{AUTH}/admin/mfa/webauthn/confirm",
            json={"challenge_token": challenge["challenge_token"], "credential": {}},
        )
        assert refused.status_code == 401
        assert refused.json()["code"] == "AUTH_MFA_INVALID"
        assert "access_token" not in refused.json()

    locked = await client.post(
        f"{AUTH}/admin/mfa/webauthn/confirm",
        json={"challenge_token": challenge["challenge_token"], "credential": {}},
    )
    assert locked.status_code == 423
    assert locked.json()["code"] == "AUTH_ACCOUNT_LOCKED"
    assert locked.json()["retry_after_seconds"] == 900
    assert "access_token" not in locked.json()

    still_locked = await client.post(
        f"{AUTH}/admin/mfa/webauthn/confirm",
        json={"challenge_token": challenge["challenge_token"], "credential": {}},
    )
    assert still_locked.status_code == 423


async def test_admin_refresh_only_uses_live_role_and_scope(
    client: AsyncClient, db: AsyncSession, admin_user: dict[str, str]
) -> None:
    challenge = await _challenge(client, admin_user)
    pair, _ = await _totp_pair(client, challenge["challenge_token"])
    user_id = uuid.UUID(admin_user["id"])

    generic = await client.post(
        f"{AUTH}/refresh", json={"refresh_token": pair["refresh_token"]}
    )
    assert generic.status_code == 401

    await admin_service.configure_admin_profile(
        db, user_id=user_id, position=AdminPosition.dean, college_id="college-1"
    )
    stale_scope = await client.post(
        f"{AUTH}/refresh", json={"refresh_token": pair["refresh_token"]}
    )
    assert stale_scope.status_code == 401
    updated = await client.post(
        f"{AUTH}/admin/refresh", json={"refresh_token": pair["refresh_token"]}
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["position"] == "dean"
    assert updated.json()["college_id"] == "college-1"

    await iam_service.remove_user_from_group(
        db, user_id, int(admin_user["admin_group_id"])
    )
    refused = await client.post(
        f"{AUTH}/admin/refresh",
        json={"refresh_token": updated.json()["refresh_token"]},
    )
    assert refused.status_code == 401
    generic_without_role = await client.post(
        f"{AUTH}/refresh",
        json={"refresh_token": updated.json()["refresh_token"]},
    )
    assert generic_without_role.status_code == 401


def test_webauthn_registration_verifies_challenge_rp_origin_and_user(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict = {}

    def verify(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(
            credential_id=b"\x01\x02\x03",
            credential_public_key=b"\x04\x05\x06",
            sign_count=3,
        )

    monkeypatch.setattr(security, "verify_registration_response", verify)
    result = security.verify_webauthn_registration(
        credential={"id": "AQID"}, challenge="AQID"
    )
    assert result == ("AQID", "BAUG", 3)
    assert seen["expected_challenge"] == b"\x01\x02\x03"
    assert seen["expected_rp_id"] == security.settings.webauthn_rp_id
    assert seen["expected_origin"] == security.settings.webauthn_origin
    assert seen["require_user_verification"] is True

    monkeypatch.setattr(
        security,
        "verify_registration_response",
        lambda **_kwargs: (_ for _ in ()).throw(InvalidRegistrationResponse()),
    )
    assert (
        security.verify_webauthn_registration(credential={}, challenge="AQID") is None
    )


async def test_password_reset_expires_admin_session_and_pending_challenge(
    client, db, admin_user, sent_emails, drain_outbox
):
    from datetime import timedelta

    from sqlalchemy import func, select

    from cbpupsis_database.models.auth import (
        AuthenticationFailure,
        AuthenticationLockout,
        AuthFailureStep,
    )
    from tests.conftest import token_from_email

    challenge = await _challenge(client, admin_user)
    pair, _code = await _totp_pair(client, challenge["challenge_token"])
    pending = await _challenge(client, admin_user)
    uid = uuid.UUID(admin_user["id"])
    db.add(
        AuthenticationLockout(
            user_id=uid, locked_until=datetime.now(UTC) + timedelta(minutes=15)
        )
    )
    db.add(
        AuthenticationFailure(
            user_id=uid, step=AuthFailureStep.credentials, occurred_at=datetime.now(UTC)
        )
    )
    await db.commit()
    sent_emails.clear()
    request = await client.post(
        f"{AUTH}/forgot-password", json={"identifier": admin_user["email"]}
    )
    assert request.status_code == 202
    await drain_outbox()
    [mail] = [m for m in sent_emails if "token=" in m["body"]]
    token = token_from_email(mail)
    reset = await client.post(
        f"{AUTH}/reset-password", json={"token": token, "new_password": "Strong1!"}
    )
    assert reset.status_code == 200
    assert reset.json()["sessionsRevoked"] == 1
    access = await client.get(
        "/api/v1/admin/me", headers={"Authorization": "Bearer " + pair["access_token"]}
    )
    refresh = await client.post(
        f"{AUTH}/admin/refresh", json={"refresh_token": pair["refresh_token"]}
    )
    assert access.status_code == refresh.status_code == 401
    assert access.json()["code"] == refresh.json()["code"] == "AUTH_SESSION_EXPIRED"
    replay = await client.post(
        f"{AUTH}/admin/mfa/verify",
        json={"challenge_token": pending["challenge_token"], "code": "000000"},
    )
    assert replay.status_code == 401
    assert await db.get(AuthenticationLockout, uid) is None
    assert (
        await db.scalar(
            select(func.count())
            .select_from(AuthenticationFailure)
            .where(AuthenticationFailure.user_id == uid)
        )
        == 0
    )


async def test_unknown_client_address_still_signs_in_with_a_null_address(
    client: AsyncClient,
    addressless_client: AsyncClient,
    db: AsyncSession,
    admin_user: dict[str, str],
) -> None:
    """No usable caller address never blocks sign-in; NULL is stored."""
    challenge = await _challenge(addressless_client, admin_user)
    await _totp_pair(addressless_client, challenge["challenge_token"])

    uid = uuid.UUID(admin_user["id"])
    sessions = (
        await db.scalars(
            select(UserActiveSession.ip_address).where(UserActiveSession.user_id == uid)
        )
    ).all()
    ledger = (
        await db.scalars(
            select(AuthAuditLog.ip_address).where(AuthAuditLog.user_id == uid)
        )
    ).all()
    assert sessions == [None]
    assert ledger == [None]


@pytest.mark.parametrize("skip", [False, True])
async def test_an_expired_temporary_password_is_refused_at_admin_sign_in(
    client: AsyncClient, db: AsyncSession, admin_user: dict[str, str], monkeypatch, skip
) -> None:
    from datetime import timedelta

    from cbpupsis_core.config import settings
    from cbpupsis_shared.domains.auth.security import hash_password
    from cbpupsis_shared.domains.users import service as users_service

    monkeypatch.setattr(settings, "development_mfa_skip", skip)
    await users_service.stage_temporary_password(
        db,
        uuid.UUID(admin_user["id"]),
        hash_password(admin_user["password"]),
        datetime.now(UTC) - timedelta(minutes=1),
    )
    await db.commit()
    response = await client.post(
        f"{AUTH}/admin/login",
        json={"email": admin_user["email"], "password": admin_user["password"]},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "AUTH_TEMPORARY_PASSWORD_EXPIRED"
