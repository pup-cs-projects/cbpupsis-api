"""FR-001: what sign-in tells a client, and how the idle clock is kept.

Covers api#130 (``passwordChangeRequired`` and the password change answer), api#131
(``idleTimeoutSeconds`` and keep-alive), and the at-most-once-per-interval activity
write of #338, which must not weaken the idle limit or revocation.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_admin.domains.admin_auth import service as admin_service
from cbpupsis_core.config import settings
from cbpupsis_database.models.auth import UserActiveSession
from cbpupsis_database.models.iam import Group
from cbpupsis_database.models.users import (
    FacultyProfile,
    StudentProfile,
    User,
    UserProfile,
)
from cbpupsis_shared.domains.auth import service as auth_service
from cbpupsis_shared.domains.auth.security import hash_password, totp_at
from cbpupsis_shared.domains.auth.service.sessions import TOUCH_INTERVAL, as_utc
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import ADMIN_GROUP, SUPERADMIN_GROUP
from cbpupsis_shared.domains.users.constants import AdminPosition

AUTH = "/api/v1/auth"
PASSWORD = "Sign-in-Password-1!"
NUMBER = "2021-00123-MN-0"
BIRTHDATE = date(2003, 5, 14)
ROLES = ("student", "faculty", "admin", "superadmin")


async def _account(db: AsyncSession, role: str, *, temporary: bool) -> User:
    user = User(
        email=f"{role}@example.com",
        password_hash=hash_password(PASSWORD),
        is_active=True,
        email_verified_at=datetime.now(UTC),
        password_change_required=temporary,
        temporary_password_expires_at=(
            datetime.now(UTC) + timedelta(days=1) if temporary else None
        ),
    )
    db.add(user)
    await db.flush()
    if role == "student":
        db.add(
            UserProfile(
                user_id=user.id, first_name="A", last_name="B", birthdate=BIRTHDATE
            )
        )
        db.add(
            StudentProfile(
                user_id=user.id,
                student_number=NUMBER,
                program_id=uuid.uuid4(),
                year_level=1,
                enrollment_status="enrolled",
            )
        )
    elif role == "faculty":
        db.add(FacultyProfile(user_id=user.id, employee_id=NUMBER, department="CS"))
    await db.commit()
    if role in {"admin", "superadmin"}:
        name = ADMIN_GROUP if role == "admin" else SUPERADMIN_GROUP
        group = await iam_service.create_group(db, name=name)
        await iam_service.add_user_to_group(db, user.id, group.id)
    if role == "admin":
        await admin_service.configure_admin_profile(
            db, user_id=user.id, position=AdminPosition.registrar
        )
    return user


async def _sign_in(client: AsyncClient, user: User, role: str) -> dict:
    """The role's final sign-in answer: student login, or the MFA confirm step."""
    identifier = {
        "student": {"student_number": NUMBER, "birthdate": str(BIRTHDATE)},
        "faculty": {"employee_id": NUMBER},
    }.get(role, {"email": user.email})
    login = await client.post(
        f"{AUTH}/{role}/login", json={**identifier, "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    if role == "student":
        return login.json()
    challenge = login.json()["challenge_token"]
    enrolled = await client.post(
        f"{AUTH}/{role}/mfa/totp/enroll", json={"challenge_token": challenge}
    )
    uri = enrolled.json()["provisioning_uri"]
    secret = uri.split("secret=")[1].split("&")[0]
    confirmed = await client.post(
        f"{AUTH}/{role}/mfa/totp/confirm",
        json={
            "challenge_token": challenge,
            "code": totp_at(secret, int(datetime.now(UTC).timestamp()) // 30),
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    return confirmed.json()


def _bearer(pair: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {pair['access_token']}"}


async def _session(db: AsyncSession) -> UserActiveSession:
    return (await db.scalars(select(UserActiveSession))).one()


async def _last_activity(db: AsyncSession) -> datetime:
    # SQLite hands the column back without its offset.
    return as_utc((await _session(db)).last_activity_at)


async def _set_idle(db: AsyncSession, idle: timedelta) -> datetime:
    session = await _session(db)
    stored = datetime.now(UTC) - idle
    session.last_activity_at = stored
    await db.commit()
    return stored


@pytest.mark.parametrize("temporary", [True, False])
@pytest.mark.parametrize("role", ROLES)
async def test_fr001_sign_in_refresh_and_password_change_answers(
    client: AsyncClient, db: AsyncSession, role: str, temporary: bool
) -> None:
    user = await _account(db, role, temporary=temporary)
    pair = await _sign_in(client, user, role)
    assert pair["passwordChangeRequired"] is temporary
    assert pair["idleTimeoutSeconds"] == 900

    refreshed = await client.post(
        f"{AUTH}/{role}/refresh", json={"refresh_token": pair["refresh_token"]}
    )
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["idleTimeoutSeconds"] == 900

    changed = await client.post(
        f"{AUTH}/change-password",
        headers=_bearer(refreshed.json()),
        json={"current_password": PASSWORD, "new_password": "My-own-password-42!"},
    )
    assert changed.status_code == 200, changed.text
    body = changed.json()
    assert body["role"] == role
    assert body["expiresIn"] == settings.access_token_ttl_minutes * 60
    assert body["idleTimeoutSeconds"] == 900
    assert body["passwordChangeRequired"] is False
    assert body["access_token"] and body["refresh_token"]


async def test_fr001_mfa_verify_answer_has_the_flag(
    client: AsyncClient, db: AsyncSession, monkeypatch
) -> None:
    """A returning faculty member finishes at /mfa/verify, not at confirm."""
    user = await _account(db, "faculty", temporary=True)
    await _sign_in(client, user, "faculty")
    codes = await auth_service.issue_recovery_codes(db, user.id)
    await db.commit()
    login = await client.post(
        f"{AUTH}/faculty/login", json={"employee_id": NUMBER, "password": PASSWORD}
    )
    verified = await client.post(
        f"{AUTH}/faculty/mfa/verify",
        json={
            "challenge_token": login.json()["challenge_token"],
            "recovery_code": codes[0],
        },
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["passwordChangeRequired"] is True
    assert verified.json()["idleTimeoutSeconds"] == 900


async def test_fr001_idle_timeout_follows_the_setting(
    client: AsyncClient, db: AsyncSession, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "session_idle_timeout_minutes", 5)
    user = await _account(db, "student", temporary=False)
    pair = await _sign_in(client, user, "student")
    assert pair["idleTimeoutSeconds"] == 300


@pytest.mark.parametrize("role", ROLES)
async def test_fr001_keep_alive_restarts_the_idle_clock(
    client: AsyncClient, db: AsyncSession, role: str
) -> None:
    user = await _account(db, role, temporary=False)
    headers = _bearer(await _sign_in(client, user, role))
    # Also while an earlier write still covers the moment: never throttled.
    for idle in (-TOUCH_INTERVAL, timedelta(seconds=5), timedelta(minutes=14)):
        await _set_idle(db, idle)
        before = datetime.now(UTC)
        response = await client.post(f"{AUTH}/keep-alive", headers=headers)
        assert response.status_code == 204, response.text
        assert response.content == b""
        assert before <= await _last_activity(db) <= datetime.now(UTC)


async def test_fr001_keep_alive_is_open_during_a_forced_change(
    client: AsyncClient, db: AsyncSession
) -> None:
    user = await _account(db, "student", temporary=True)
    headers = _bearer(await _sign_in(client, user, "student"))
    response = await client.post(f"{AUTH}/keep-alive", headers=headers)
    assert response.status_code == 204
    blocked = await client.get(f"{AUTH}/student/me", headers=headers)
    assert blocked.json()["code"] == "PASSWORD_CHANGE_REQUIRED"


async def test_fr001_keep_alive_cannot_revive_an_idle_session(
    client: AsyncClient, db: AsyncSession
) -> None:
    user = await _account(db, "student", temporary=False)
    headers = _bearer(await _sign_in(client, user, "student"))
    await _set_idle(db, timedelta(minutes=15))
    for _ in range(2):
        response = await client.post(f"{AUTH}/keep-alive", headers=headers)
        assert response.status_code == 401
        assert response.json()["code"] == "AUTH_SESSION_EXPIRED"
    assert (await client.post(f"{AUTH}/keep-alive")).status_code == 401


async def test_issue_338_activity_is_written_at_most_once_per_interval(
    client: AsyncClient, db: AsyncSession
) -> None:
    user = await _account(db, "student", temporary=False)
    headers = _bearer(await _sign_in(client, user, "student"))
    statements: list[str] = []

    def record(_c, _cur, statement, _p, _ctx, _many):
        statements.append(statement.upper())

    async def get_me() -> list[str]:
        statements.clear()
        response = await client.get(f"{AUTH}/student/me", headers=headers)
        assert response.status_code == 200, response.text
        return [s for s in statements if s.startswith(("UPDATE", "INSERT", "DELETE"))]

    await _set_idle(db, timedelta(seconds=1))
    engine = db.bind.sync_engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        assert len(await get_me()) == 1
        stored = await _last_activity(db)
        assert await get_me() == []
        assert await get_me() == []
        assert await _last_activity(db) == stored
    finally:
        event.remove(engine, "before_cursor_execute", record)


async def test_issue_338_the_throttle_never_ends_a_session_early(
    client: AsyncClient, db: AsyncSession
) -> None:
    """The last request an unwritten interval can hide still gets 15 full minutes,
    and the session is gone at most one interval after that."""
    user = await _account(db, "student", temporary=False)
    headers = _bearer(await _sign_in(client, user, "student"))
    me = f"{AUTH}/student/me"
    await _set_idle(db, timedelta(seconds=1))
    before = datetime.now(UTC)
    assert (await client.get(me, headers=headers)).status_code == 200
    after = datetime.now(UTC)

    # Every request the write covers happens no later than the stored time, which
    # the idle limit is counted from, and that is at most one interval ahead.
    stored = await _last_activity(db)
    assert before + TOUCH_INTERVAL <= stored <= after + TOUCH_INTERVAL

    limit = timedelta(minutes=15)
    await _set_idle(db, limit - timedelta(seconds=5))
    assert (await client.get(me, headers=headers)).status_code == 200
    await _set_idle(db, limit)
    ended = await client.get(me, headers=headers)
    assert ended.status_code == 401
    assert ended.json()["code"] == "AUTH_SESSION_EXPIRED"


async def test_issue_338_revocation_still_applies_to_the_next_request(
    client: AsyncClient, db: AsyncSession
) -> None:
    """Inside the interval nothing is written, but everything is still read."""
    user = await _account(db, "student", temporary=False)
    headers = _bearer(await _sign_in(client, user, "student"))
    me = f"{AUTH}/student/me"
    assert (await client.get(me, headers=headers)).status_code == 200

    user.is_active = False
    await db.commit()
    assert (await client.get(me, headers=headers)).status_code == 401
    user.is_active = True
    await db.commit()
    assert (await client.get(me, headers=headers)).status_code == 200

    await auth_service.revoke_all_for_user(db, user.id)
    response = await client.get(me, headers=headers)
    assert response.status_code == 401
    assert response.json()["code"] == "AUTH_SESSION_EXPIRED"


async def test_issue_338_a_new_superadmin_membership_still_closes_the_session(
    client: AsyncClient, db: AsyncSession
) -> None:
    """Grants skip re-reading the membership only because auth just checked it."""
    user = await _account(db, "student", temporary=False)
    headers = _bearer(await _sign_in(client, user, "student"))
    group = Group(name=SUPERADMIN_GROUP)
    db.add(group)
    await db.commit()
    await iam_service.add_user_to_group(db, user.id, group.id)
    response = await client.get("/api/v1/student/dashboard", headers=headers)
    assert response.status_code in {401, 403}
