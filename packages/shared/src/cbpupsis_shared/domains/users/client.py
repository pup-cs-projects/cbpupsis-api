"""Internal client for the users domain — the extraction swap point.

Other domains depend on THIS module, never on ``service.py`` directly. Today it
forwards to the local service; if users is ever extracted into its own service,
only this file changes to make an HTTP call, and its callers stay untouched.

It returns DTOs (``UserRead``), never ORM objects — an ORM object crossing a
domain boundary would carry a session and a table dependency with it, which is
exactly what a service split cannot preserve.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.users import AdminPosition
from cbpupsis_shared.domains.users import service
from cbpupsis_shared.domains.users.schemas import (
    AccountCreate,
    AdminProfileRead,
    AvatarRead,
    EmergencyContactRead,
    FacultyProfileRead,
    FacultyRosterIdentity,
    OverloadStudentIdentity,
    ScheduleIdentity,
    StudentProfileRead,
    UserProfileRead,
    UserRead,
)
from cbpupsis_shared.domains.users.service import (
    AccountProblem,
    SignInSubject,
    record_identity,
)

__all__ = [
    "AccountProblem",
    "AvatarRead",
    "EmergencyContactRead",
    "FacultyRosterIdentity",
    "SignInSubject",
    "StudentProfileRead",
    "UserProfileRead",
    "admin_scope",
    "bind_students_for_curriculum_version",
    "count_pii_by_key",
    "count_students_by_curriculum",
    "faculty_roster_identities",
    "find_account_problems",
    "get_active_user",
    "get_admin_profile",
    "get_avatar",
    "get_email_sign_in",
    "get_emergency_contact",
    "get_faculty_profile",
    "get_faculty_sign_in",
    "get_session_version",
    "get_student_by_number",
    "get_student_profile",
    "get_student_sign_in",
    "get_user",
    "get_user_profile",
    "invalidate_role_sessions",
    "list_emergency_contacts",
    "list_student_profiles",
    "lock_active_user",
    "lock_role_subject",
    "overload_student_identities",
    "record_identity",
    "reencrypt_pii",
    "save_admin_profile",
    "schedule_identity",
    "schedule_names",
    "stage_admin_deactivation_override",
    "stage_create_emergency_contact",
    "stage_delete_emergency_contact",
    "stage_replace_avatar",
    "stage_update_emergency_contact",
    "stage_update_faculty_profile",
    "stage_update_student_program",
    "stage_update_user_profile",
    "user_exists",
]


async def overload_student_identities(
    db: AsyncSession, student_ids: set[uuid.UUID]
) -> dict[uuid.UUID, OverloadStudentIdentity]:
    return await service.overload_student_identities(db, student_ids)


async def faculty_roster_identities(
    db: AsyncSession, student_ids: set[uuid.UUID]
) -> dict[uuid.UUID, FacultyRosterIdentity]:
    return await service.faculty_roster_identities(db, student_ids)


async def schedule_identity(
    db: AsyncSession, user_id: uuid.UUID
) -> ScheduleIdentity | None:
    return await service.schedule_identity(db, user_id)


async def schedule_names(
    db: AsyncSession, ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    return await service.schedule_names(db, ids)


async def get_user(db: AsyncSession, user_id: uuid.UUID) -> UserRead:
    """Return a user as a DTO. Raises NotFoundError if absent."""
    user = await service.get_by_id(db, user_id)
    return UserRead.model_validate(user)
    # After extraction, this becomes roughly:
    # resp = await http_client.get(f"{settings.users_service_url}/users/{user_id}")
    # return UserRead.model_validate(resp.json())


async def user_exists(db: AsyncSession, user_id: uuid.UUID) -> bool:
    """Return whether a live user exists — the cross-domain integrity check
    that replaces a database-level foreign key."""
    return await service.get_active_user(db, user_id) is not None


async def stage_admin_deactivation_override(
    db: AsyncSession, *, actor_id: uuid.UUID, user_id: uuid.UUID
):
    return await service.stage_admin_deactivation_override(
        db, actor_id=actor_id, user_id=user_id
    )


async def invalidate_role_sessions(db: AsyncSession, user_id: uuid.UUID) -> None:
    from cbpupsis_shared.domains.auth import client as auth_client  # noqa: PLC0415

    await auth_client.stage_revoke_all_sessions(db, user_id)


async def lock_role_subject(db: AsyncSession, user_id: uuid.UUID) -> UserRead:
    return UserRead.model_validate(
        await service.get_role_subject_for_update(db, user_id)
    )


async def get_email_sign_in(db: AsyncSession, email: str) -> SignInSubject | None:
    """Return who holds an email, for the Admin and Superadmin sign-ins."""
    return await service.get_email_sign_in(db, email)


async def get_session_version(db: AsyncSession, user_id: uuid.UUID) -> int | None:
    return await service.get_session_version(db, user_id)


async def get_student_sign_in(
    db: AsyncSession, student_number: str
) -> SignInSubject | None:
    """Return who holds a student number, for the student sign-in domain."""
    return await service.get_student_sign_in(db, student_number)


async def get_faculty_sign_in(
    db: AsyncSession, employee_id: str
) -> SignInSubject | None:
    """Return who holds an employee id, for the faculty sign-in domain."""
    return await service.get_faculty_sign_in(db, employee_id)


async def get_faculty_profile(
    db: AsyncSession, user_id: uuid.UUID
) -> FacultyProfileRead | None:
    return await service.get_faculty_profile(db, user_id)


async def stage_update_faculty_profile(
    db: AsyncSession, user_id: uuid.UUID, **fields: object
) -> FacultyProfileRead:
    return await service.stage_update_faculty_profile(db, user_id, **fields)


async def get_user_profile(
    db: AsyncSession, user_id: uuid.UUID
) -> UserProfileRead | None:
    return await service.get_user_profile(db, user_id)


async def get_student_profile(
    db: AsyncSession, user_id: uuid.UUID
) -> StudentProfileRead | None:
    return await service.get_student_profile(db, user_id)


async def stage_update_user_profile(
    db: AsyncSession, user_id: uuid.UUID, **fields: object
) -> UserProfileRead:
    return await service.stage_update_user_profile(db, user_id, **fields)


async def stage_replace_avatar(
    db: AsyncSession, user_id: uuid.UUID, *, content: bytes, content_type: str
) -> AvatarRead:
    return await service.stage_replace_avatar(
        db, user_id, content=content, content_type=content_type
    )


async def get_avatar(db: AsyncSession, avatar_id: uuid.UUID) -> AvatarRead | None:
    return await service.get_avatar(db, avatar_id)


async def list_emergency_contacts(
    db: AsyncSession, user_id: uuid.UUID
) -> list[EmergencyContactRead]:
    return await service.list_emergency_contacts(db, user_id)


async def get_emergency_contact(
    db: AsyncSession, contact_id: uuid.UUID
) -> EmergencyContactRead | None:
    return await service.get_emergency_contact(db, contact_id)


async def stage_create_emergency_contact(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    contact_name: str,
    relationship: str,
    phone_number: str,
    email: str | None = None,
    address: str | None = None,
    is_primary: bool = False,
) -> EmergencyContactRead:
    return await service.stage_create_emergency_contact(
        db,
        user_id=user_id,
        contact_name=contact_name,
        relationship=relationship,
        phone_number=phone_number,
        email=email,
        address=address,
        is_primary=is_primary,
    )


async def stage_update_emergency_contact(
    db: AsyncSession, contact_id: uuid.UUID, **fields: object
) -> EmergencyContactRead | None:
    return await service.stage_update_emergency_contact(db, contact_id, **fields)


async def stage_delete_emergency_contact(
    db: AsyncSession, contact_id: uuid.UUID
) -> EmergencyContactRead | None:
    return await service.stage_delete_emergency_contact(db, contact_id)


async def get_admin_profile(
    db: AsyncSession, user_id: uuid.UUID
) -> AdminProfileRead | None:
    return await service.get_admin_profile(db, user_id)


async def save_admin_profile(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    position: AdminPosition,
    department: str | None,
    college: str | None,
) -> AdminProfileRead:
    return await service.save_admin_profile(
        db,
        user_id=user_id,
        position=position,
        department=department,
        college=college,
    )


async def get_active_user(db: AsyncSession, user_id: uuid.UUID) -> UserRead | None:
    """Return a live, active user as a DTO, or ``None``."""
    user = await service.get_active_user(db, user_id)
    return None if user is None else UserRead.model_validate(user)


async def lock_active_user(db: AsyncSession, user_id: uuid.UUID) -> UserRead | None:
    """Take the account row lock shared with resets; ``None`` if not usable."""
    user = await service.get_active_user_for_update(db, user_id)
    return None if user is None else UserRead.model_validate(user)


def admin_scope(
    position: AdminPosition, department: str | None, college: str | None
) -> tuple[str | None, str | None]:
    return service.admin_scope(position, department, college)


async def find_account_problems(
    db: AsyncSession, accounts: Sequence[AccountCreate]
) -> list[AccountProblem]:
    """Check new accounts against each other and existing accounts."""
    problems, _program_ids = await service.find_account_problems(db, accounts)
    return problems


async def get_student_by_number(
    db: AsyncSession, student_number: str
) -> StudentProfileRead | None:
    """Return a student profile by student number, or None."""
    return await service.get_student_by_number(db, student_number)


async def student_ids_in_programs(db: AsyncSession, program_ids):
    return await service.student_ids_in_programs(db, program_ids)


async def count_students_by_curriculum(
    db: AsyncSession, curriculum_id: uuid.UUID
) -> int:
    return await service.count_students_by_curriculum(db, curriculum_id)


async def list_student_profiles(
    db: AsyncSession, user_ids: Sequence[uuid.UUID]
) -> list[StudentProfileRead]:
    return await service.list_student_profiles(db, user_ids)


async def bind_students_for_curriculum_version(
    db: AsyncSession,
    *,
    program_id: uuid.UUID,
    curriculum_id: uuid.UUID,
    effective_admission_year: int,
) -> list[uuid.UUID]:
    return await service.bind_students_for_curriculum_version(
        db,
        program_id=program_id,
        curriculum_id=curriculum_id,
        effective_admission_year=effective_admission_year,
    )


async def stage_update_student_program(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    program_id: uuid.UUID,
    curriculum_id: uuid.UUID | None,
) -> tuple[uuid.UUID, uuid.UUID | None, StudentProfileRead]:
    return await service.stage_update_student_program(
        db,
        user_id,
        program_id=program_id,
        curriculum_id=curriculum_id,
    )


async def reencrypt_pii(db: AsyncSession) -> int:
    """Move all stored personal data to the current key; returns rows changed.

    Commits per batch and is safe to run again. Raises after converting what it
    could when a stored value cannot be read.
    """
    return await service.reencrypt_pii(db)


async def count_pii_by_key(db: AsyncSession) -> tuple[dict[str, int], int]:
    """Count stored personal data values by key id, and how many do not open."""
    return await service.count_pii_by_key(db)
