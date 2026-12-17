"""US-ADM-002 acceptance checks: Superadmin user management.

One test (or more) per row of the Responses tables in task #192. The create,
deactivate, reactivate, and reissue routes shipped before this story; these
tests prove them against the acceptance criteria. The role filter and the CSV
export are new.

The audit trail is read back over HTTP at ``GET /api/v1/audit`` (the shared
audit router, served by the admin app), not straight from the table.
"""

from __future__ import annotations

import csv
import io
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.iam import Group
from cbpupsis_database.models.users import User
from cbpupsis_shared.domains.auth import service as auth_service
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import (
    CHAIR_GROUP,
    DEAN_GROUP,
    REGISTRAR_GROUP,
    STUDENT_GROUP,
)
from cbpupsis_shared.domains.users import service as users_service
from tests.conftest import temporary_password_from

USERS = "/api/v1/admin/users"
EXPORT = f"{USERS}/export"
AUDIT = "/api/v1/audit"
PASSWORD = "a-long-enough-password"

STUDENT = {
    "first_name": "Ana",
    "surname": "Reyes",
    "email": "ana.reyes@example.com",
    "role": "student",
    "institutional_id": "2024-00001-MN-0",
    "birthdate": "2005-02-14",
    "program": "bscs",
    "year_level": 1,
}
FACULTY = {
    "first_name": "Ben",
    "surname": "Cruz",
    "email": "ben.cruz@example.com",
    "role": "faculty",
    "institutional_id": "2015-00042-MN-1",
    "department": "Computer Science",
}
REGISTRAR = {
    "first_name": "Cora",
    "surname": "Diaz",
    "email": "cora.diaz@example.com",
    "role": "admin_registrar",
}


@pytest.fixture
async def superadmin(
    superadmin_headers, registered_user, grant, role_groups, active_program
) -> dict[str, str]:
    """A Superadmin session holding the permissions seed_iam gives the group."""
    user_id = uuid.UUID(registered_user["id"])
    for action in ("ReadAllUser", "ManageUser", "ReadAllAuditEntry"):
        await grant(user_id, action)
    return superadmin_headers


async def _create(client: AsyncClient, headers, body: dict) -> dict:
    response = await client.post(USERS, headers=headers, json=body)
    assert response.status_code == 201, response.text
    return response.json()


async def _signed_in_account(db: AsyncSession, make_user, email: str):
    user = await make_user(email)
    await users_service.mark_email_verified(db, user.id)
    return user


async def _login(client: AsyncClient, email: str):
    return await client.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )


async def _audit(client: AsyncClient, headers, **params) -> list[dict]:
    response = await client.get(AUDIT, headers=headers, params=params)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _csv_rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


# ---------- AC-ADM-002.1 ----------


async def test_ac_adm_002_1_create_is_201_and_mails_a_temporary_password(
    client, db, superadmin, drain_outbox, sent_emails
):
    body = await _create(client, superadmin, STUDENT)

    assert body["email"] == STUDENT["email"]
    await drain_outbox()
    [message] = [m for m in sent_emails if m["to"] == STUDENT["email"]]
    assert temporary_password_from(message)
    user = await db.get(User, uuid.UUID(body["id"]), populate_existing=True)
    assert user.password_change_required is True


# ---------- AC-ADM-002.2 ----------


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"institutional_id": STUDENT["institutional_id"]}, "institutional_id"),
        ({"email": STUDENT["email"]}, "email"),
    ],
)
async def test_ac_adm_002_2_taken_id_or_email_is_409_and_creates_nothing(
    client, db, superadmin, change, field
):
    await _create(client, superadmin, STUDENT)
    before = await db.scalar(select(func.count()).select_from(User))

    response = await client.post(
        USERS,
        headers=superadmin,
        json={
            **STUDENT,
            "email": "someone.else@example.com",
            "institutional_id": "2024-00002-MN-0",
            **change,
        },
    )

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "USER_ALREADY_EXISTS"
    assert response.json()["field"] == field
    assert await db.scalar(select(func.count()).select_from(User)) == before


# ---------- AC-ADM-002.3 ----------


async def test_ac_adm_002_3_rows_carry_name_institutional_id_role_and_status(
    client, superadmin
):
    student = await _create(client, superadmin, STUDENT)

    response = await client.get(USERS, headers=superadmin)

    assert response.status_code == 200, response.text
    [row] = [r for r in response.json()["items"] if r["id"] == student["id"]]
    assert row["name"] == "Ana Reyes"
    assert row["institutional_id"] == STUDENT["institutional_id"]
    assert row["role"] == "STUDENT"
    assert row["is_active"] is True


async def test_ac_adm_002_3_role_filter_lists_only_that_role(
    client, superadmin, registered_user
):
    student = await _create(client, superadmin, STUDENT)
    faculty = await _create(client, superadmin, FACULTY)
    registrar = await _create(client, superadmin, REGISTRAR)
    expected = {
        "STUDENT": {student["id"]},
        "FACULTY": {faculty["id"]},
        "ADMIN": {registrar["id"]},
        "SUPERADMIN": {registered_user["id"]},
    }

    for role, ids in expected.items():
        response = await client.get(USERS, headers=superadmin, params={"role": role})
        assert response.status_code == 200, response.text
        body = response.json()
        assert {row["id"] for row in body["items"]} == ids, role
        assert body["total"] == len(ids)
        assert {row["role"] for row in body["items"]} == {role}


async def test_ac_adm_002_3_role_filter_is_case_insensitive(client, superadmin):
    student = await _create(client, superadmin, STUDENT)

    response = await client.get(USERS, headers=superadmin, params={"role": "student"})

    assert [row["id"] for row in response.json()["items"]] == [student["id"]]


async def test_ac_adm_002_3_role_and_status_filters_combine(
    client, db, superadmin, make_user, grant
):
    active = await _create(client, superadmin, STUDENT)
    suspended = await _create(
        client,
        superadmin,
        {
            **STUDENT,
            "email": "suspended@example.com",
            "institutional_id": "2024-00002-MN-0",
        },
    )
    response = await client.post(
        f"{USERS}/{suspended['id']}/deactivate", headers=superadmin
    )
    assert response.status_code == 200, response.text

    inactive = await client.get(
        USERS, headers=superadmin, params={"role": "STUDENT", "is_active": "false"}
    )
    live = await client.get(
        USERS, headers=superadmin, params={"role": "STUDENT", "is_active": "true"}
    )

    assert [row["id"] for row in inactive.json()["items"]] == [suspended["id"]]
    assert [row["id"] for row in live.json()["items"]] == [active["id"]]


async def test_ac_adm_002_3_unknown_role_filter_is_422_validation_error(
    client, superadmin
):
    response = await client.get(USERS, headers=superadmin, params={"role": "DEAN"})

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert response.json()["field"] == "role"


# ---------- AC-ADM-002.4 ----------


async def test_ac_adm_002_4_deactivate_ends_every_session_and_blocks_sign_in(
    client, db, superadmin, make_user
):
    target = await _signed_in_account(db, make_user, "target@example.com")
    first = (await _login(client, "target@example.com")).json()
    second = (await _login(client, "target@example.com")).json()

    response = await client.post(f"{USERS}/{target.id}/deactivate", headers=superadmin)

    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is False
    for pair in (first, second):
        me = await client.get(
            "/api/v1/users/me",
            headers={"Authorization": f"Bearer {pair['access_token']}"},
        )
        assert me.status_code == 401, me.text
    assert (await _login(client, "target@example.com")).status_code != 200


# ---------- AC-ADM-002.5 ----------


async def test_ac_adm_002_5_reactivate_restores_sign_in(
    client, db, superadmin, make_user
):
    target = await _signed_in_account(db, make_user, "target@example.com")
    await client.post(f"{USERS}/{target.id}/deactivate", headers=superadmin)
    assert (await _login(client, "target@example.com")).status_code != 200

    response = await client.post(f"{USERS}/{target.id}/reactivate", headers=superadmin)

    assert response.status_code == 200, response.text
    assert response.json()["is_active"] is True
    login = await _login(client, "target@example.com")
    assert login.status_code == 200, login.text


# ---------- AC-ADM-002.6 ----------


async def test_ac_adm_002_6_reissue_mails_a_new_password_and_ends_every_session(
    client, db, superadmin, make_user, drain_outbox, sent_emails
):
    target = await _signed_in_account(db, make_user, "target@example.com")
    pair = (await _login(client, "target@example.com")).json()

    response = await client.post(
        f"{USERS}/{target.id}/reissue-temporary-password", headers=superadmin
    )

    assert response.status_code == 204, response.text
    await drain_outbox()
    [message] = [m for m in sent_emails if m["to"] == "target@example.com"]
    new_password = temporary_password_from(message)
    me = await client.get(
        "/api/v1/users/me", headers={"Authorization": f"Bearer {pair['access_token']}"}
    )
    assert me.status_code == 401, me.text
    assert (await _login(client, "target@example.com")).status_code != 200
    renewed = await client.post(
        "/api/v1/auth/login",
        json={"email": "target@example.com", "password": new_password},
    )
    assert renewed.status_code == 200, renewed.text


# ---------- AC-ADM-002.7 ----------


async def test_ac_adm_002_7_deactivating_yourself_is_422(
    client, db, superadmin, registered_user
):
    response = await client.post(
        f"{USERS}/{registered_user['id']}/deactivate", headers=superadmin
    )

    assert response.status_code == 422, response.text
    user = await db.get(User, uuid.UUID(registered_user["id"]), populate_existing=True)
    assert user.is_active is True


# ---------- AC-ADM-002.8 ----------


async def test_ac_adm_002_8_each_action_writes_one_audit_entry(
    client, db, superadmin, registered_user, make_user
):
    actor = registered_user["id"]
    created = await _create(client, superadmin, STUDENT)
    target = await _signed_in_account(db, make_user, "target@example.com")
    await client.post(f"{USERS}/{target.id}/deactivate", headers=superadmin)
    await client.post(f"{USERS}/{target.id}/reactivate", headers=superadmin)
    await client.post(
        f"{USERS}/{target.id}/reissue-temporary-password", headers=superadmin
    )
    export = await client.get(EXPORT, headers=superadmin, params={"role": "STUDENT"})
    assert export.status_code == 200, export.text

    for action, target_id in (
        ("user.created", created["id"]),
        ("user.deactivated", str(target.id)),
        ("user.reactivated", str(target.id)),
        ("user.temporary_password_reissued", str(target.id)),
        ("user.exported", "users"),
    ):
        entries = await _audit(client, superadmin, action=action)
        assert len(entries) == 1, (action, entries)
        [entry] = entries
        assert entry["actor_id"] == actor
        assert entry["target_id"] == target_id
        assert entry["occurred_at"]

    [exported] = await _audit(client, superadmin, action="user.exported")
    assert exported["payload"]["row_count"] == 1
    assert exported["payload"]["filters"]["role"] == "STUDENT"
    # The trail records who exported and how much, never the exported rows.
    assert STUDENT["institutional_id"] not in str(exported)


# ---------- AC-ADM-002.9 ----------


@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"role": "STUDENT"},
        {"role": "ADMIN"},
        {"is_active": "false"},
        {"role": "STUDENT", "is_active": "true"},
    ],
)
async def test_ac_adm_002_9_export_holds_exactly_the_listed_rows(
    client, superadmin, filters
):
    await _create(client, superadmin, STUDENT)
    await _create(client, superadmin, FACULTY)
    await _create(client, superadmin, REGISTRAR)
    suspended = await _create(
        client,
        superadmin,
        {**STUDENT, "email": "s2@example.com", "institutional_id": "2024-00002-MN-0"},
    )
    await client.post(f"{USERS}/{suspended['id']}/deactivate", headers=superadmin)

    listed = await client.get(
        USERS, headers=superadmin, params={**filters, "limit": 200}
    )
    exported = await client.get(EXPORT, headers=superadmin, params=filters)

    assert exported.status_code == 200, exported.text
    assert exported.headers["content-type"].startswith("text/csv")
    assert "attachment" in exported.headers["content-disposition"]
    rows = _csv_rows(exported.text)
    items = listed.json()["items"]
    assert len(rows) == listed.json()["total"] == len(items)
    assert [row["institutionalId"] for row in rows] == [
        item["institutional_id"] or "" for item in items
    ]


async def test_ac_adm_002_9_export_columns_are_name_id_role_and_status(
    client, superadmin
):
    student = await _create(client, superadmin, STUDENT)
    await client.post(f"{USERS}/{student['id']}/deactivate", headers=superadmin)

    response = await client.get(EXPORT, headers=superadmin, params={"role": "STUDENT"})

    assert response.text.splitlines()[0] == "name,institutionalId,role,status"
    assert _csv_rows(response.text) == [
        {
            "name": "Ana Reyes",
            "institutionalId": STUDENT["institutional_id"],
            "role": "STUDENT",
            "status": "Inactive",
        }
    ]


async def test_ac_adm_002_9_export_neutralizes_spreadsheet_formulas(client, superadmin):
    await _create(client, superadmin, {**STUDENT, "first_name": "=HYPERLINK(1)"})

    response = await client.get(EXPORT, headers=superadmin, params={"role": "STUDENT"})

    assert _csv_rows(response.text)[0]["name"] == "'=HYPERLINK(1) Reyes"


async def test_ac_adm_002_9_export_with_an_unknown_role_is_422(client, superadmin):
    response = await client.get(EXPORT, headers=superadmin, params={"role": "nobody"})

    assert response.status_code == 422, response.text
    assert response.json()["code"] == "VALIDATION_ERROR"


# ---------- Scope: Registrar, Dean, Chair, and student sessions ----------

SCOPE_GROUPS = {
    "registrar": (REGISTRAR_GROUP, "admin"),
    "dean": (DEAN_GROUP, "admin"),
    "chair": (CHAIR_GROUP, "admin"),
    "student": (STUDENT_GROUP, "student"),
}

ROUTES = [
    ("POST", ""),
    ("GET", ""),
    ("GET", "/export"),
    ("POST", "/{id}/deactivate"),
    ("POST", "/{id}/reactivate"),
    ("POST", "/{id}/reissue-temporary-password"),
]


@pytest.mark.parametrize("role", list(SCOPE_GROUPS))
@pytest.mark.parametrize(("method", "suffix"), ROUTES)
async def test_ac_adm_002_scope_registrar_dean_chair_and_student_get_403(
    client, db, make_user, role_groups, active_program, role, method, suffix
):
    group_name, session_role = SCOPE_GROUPS[role]
    caller = await _signed_in_account(db, make_user, f"{role}@example.com")
    group = await db.scalar(select(Group).where(Group.name == group_name))
    await iam_service.add_user_to_group(db, caller.id, group.id)
    # Even holding every user-management permission, only a Superadmin
    # session may use these routes.
    policy = await iam_service.create_policy(
        db,
        name=f"{role}-user-admin",
        permission_actions=[
            (await iam_service.create_permission(db, action=action)).action
            for action in ("CreateUser", "ReadAllUser", "ManageUser")
        ],
    )
    await iam_service.attach_policy_to_user(db, caller.id, policy.id)
    pair = await auth_service.issue_role_session(
        db, caller.id, role=session_role, mfa=True, ip_address="127.0.0.1"
    )
    headers = {"Authorization": f"Bearer {pair.access_token}"}
    target = await _signed_in_account(db, make_user, "target@example.com")

    response = await client.request(
        method,
        USERS + suffix.format(id=target.id),
        headers=headers,
        json=STUDENT if method == "POST" and suffix == "" else None,
    )

    assert response.status_code == 403, response.text
    await db.refresh(target)
    assert target.is_active is True
