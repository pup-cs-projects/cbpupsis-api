"""HTTP routing for student profile self-service (US-STU-002)."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from fastapi import (
    APIRouter,
    Depends,
    File,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.student_auth.dependencies import (
    require_student_session,
)
from cbpupsis_api_student.domains.student_profile import service
from cbpupsis_api_student.domains.student_profile.constants import (
    AVATAR_MAX_BYTES,
    CREATE_EMERGENCY_CONTACT,
    DELETE_EMERGENCY_CONTACT,
    LOCKED_FIELDS,
    UPDATE_EMERGENCY_CONTACT,
)
from cbpupsis_api_student.domains.student_profile.exceptions import (
    ProfileFieldLockedError,
    ProfileValidationError,
)
from cbpupsis_api_student.domains.student_profile.schemas import (
    AvatarUploadRead,
    EmergencyContactCreate,
    EmergencyContactDetailRead,
    EmergencyContactUpdate,
    StudentProfileRead,
    StudentProfileUpdate,
)
from cbpupsis_core.middleware import client_ip_or_none
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.iam.dependencies import require_permission
from cbpupsis_shared.domains.users.constants import READ_PROFILE, UPDATE_PROFILE


class _NamedFieldErrorsRoute(APIRoute):
    """Answer a malformed body with this domain's 422, which names each field.

    FastAPI's own 422 has no ``code`` and repeats the submitted values, which
    here are personal data.
    """

    def get_route_handler(self) -> Callable[[Request], Awaitable[Response]]:
        handler = super().get_route_handler()

        async def named_field_errors(request: Request) -> Response:
            request.state.redact_validation_errors = True
            try:
                return await handler(request)
            except RequestValidationError as exc:
                errors: dict[str, str] = {}
                for error in exc.errors():
                    source, *path = error["loc"]
                    if source != "body":
                        continue
                    # Broken JSON carries a character position, not a field.
                    named = path and error["type"] != "json_invalid"
                    errors[str(path[0]) if named else "body"] = (
                        "Unknown field."
                        if error["type"] == "extra_forbidden"
                        else f"{error['msg']}."
                    )
                if not errors:
                    raise
                raise ProfileValidationError(errors) from None

        return named_field_errors


async def refuse_locked_fields(request: Request) -> None:
    """403 naming every locked field, before the rest of the body is checked.

    Reads the same cached body FastAPI parses; anything that is not a JSON
    object is left for the schema to refuse.
    """
    try:
        body = await request.json()
    except ValueError:
        return
    if isinstance(body, dict):
        locked = [name for name in body if name in LOCKED_FIELDS]
        if locked:
            raise ProfileFieldLockedError(locked)


router = APIRouter(
    route_class=_NamedFieldErrorsRoute,
    dependencies=[Depends(require_student_session)],
    responses={
        401: {"description": "AUTH_SESSION_EXPIRED: no live student session."},
        403: {
            "description": "Wrong role (AUTH_INSUFFICIENT_ROLE) or missing permission."
        },
    },
)


@router.get(
    "",
    response_model=StudentProfileRead,
    operation_id="get_student_profile",
    summary="Get Student Profile",
    dependencies=[Depends(require_permission(READ_PROFILE))],
)
async def get_student_profile(
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> StudentProfileRead:
    """Return the signed-in student's full profile and minimised emergency contacts."""
    return await service.get_profile(db, actor_id=user.id)


@router.patch(
    "",
    response_model=StudentProfileRead,
    operation_id="update_student_profile",
    summary="Update Student Profile",
    dependencies=[
        Depends(require_permission(UPDATE_PROFILE)),
        Depends(refuse_locked_fields),
    ],
)
async def update_student_profile(
    request: Request,
    changes: StudentProfileUpdate,
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> StudentProfileRead:
    """Update editable contact fields (phone, email, addresses).

    Returns 403 PROFILE_FIELD_LOCKED if any locked master field is submitted.
    Returns 422 VALIDATION_ERROR if a field is unknown or its format is invalid.
    On success, includes a human-readable confirmation message.
    """
    return await service.update_profile(
        db,
        actor_id=user.id,
        changes=changes,
        ip_address=client_ip_or_none(request),
    )


@router.post(
    "/avatar",
    response_model=AvatarUploadRead,
    status_code=status.HTTP_201_CREATED,
    operation_id="upload_student_avatar",
    summary="Upload Student Avatar",
    dependencies=[Depends(require_permission(UPDATE_PROFILE))],
)
async def upload_student_avatar(
    request: Request,
    file: UploadFile = File(description="JPEG or PNG profile picture up to 2 MB"),
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> AvatarUploadRead:
    """Upload a JPEG or PNG profile picture, judged by its content, not its name.

    The picture is decoded and re-encoded in the same format, so EXIF, comments,
    extra chunks, and trailing bytes are never stored or served.

    Returns 413 FILE_TOO_LARGE if file exceeds 2 MB.
    Returns 415 UNSUPPORTED_MEDIA_TYPE if content is not JPEG/PNG, does not
    decode, or is malicious. Both name the accepted formats and the limit.
    On success, returns the avatar URL and a confirmation message.
    """
    content = await file.read(AVATAR_MAX_BYTES + 1)
    return await service.upload_avatar(
        db,
        actor_id=user.id,
        content=content,
        ip_address=client_ip_or_none(request),
    )


@router.get(
    "/avatar/{avatar_id}",
    operation_id="get_student_avatar",
    summary="Get Student Avatar Image",
    dependencies=[Depends(require_permission(READ_PROFILE))],
    responses={
        200: {
            "content": {"image/jpeg": {}, "image/png": {}},
            "description": "Binary image stream of the profile picture.",
        },
        404: {"description": "Avatar not found."},
    },
)
async def get_student_avatar(
    avatar_id: uuid.UUID,
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Stream the student's own profile picture by avatar ID (see avatarUrl)."""
    content, content_type = await service.get_avatar_bytes(
        db, actor_id=user.id, avatar_id=avatar_id
    )
    return Response(
        content=content,
        media_type=content_type,
        headers={
            "Content-Disposition": "inline",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/emergency-contacts",
    response_model=list[EmergencyContactDetailRead],
    operation_id="list_student_emergency_contacts",
    summary="List Emergency Contacts",
    dependencies=[Depends(require_permission(READ_PROFILE))],
)
async def list_student_emergency_contacts(
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> list[EmergencyContactDetailRead]:
    """List emergency contacts with full details (including email and address)."""
    return await service.list_emergency_contacts(db, actor_id=user.id)


@router.post(
    "/emergency-contacts",
    response_model=EmergencyContactDetailRead,
    status_code=status.HTTP_201_CREATED,
    operation_id="create_student_emergency_contact",
    summary="Create Emergency Contact",
    dependencies=[Depends(require_permission(CREATE_EMERGENCY_CONTACT))],
)
async def create_student_emergency_contact(
    request: Request,
    data: EmergencyContactCreate,
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> EmergencyContactDetailRead:
    """Create a new emergency contact while maintaining one primary contact.

    Returns 422 VALIDATION_ERROR if a field is unknown, missing, or invalid.
    On success, returns the created contact and a confirmation message.
    """
    return await service.create_emergency_contact(
        db,
        actor_id=user.id,
        data=data,
        ip_address=client_ip_or_none(request),
    )


@router.patch(
    "/emergency-contacts/{contact_id}",
    response_model=EmergencyContactDetailRead,
    operation_id="update_student_emergency_contact",
    summary="Update Emergency Contact",
    dependencies=[Depends(require_permission(UPDATE_EMERGENCY_CONTACT))],
)
async def update_student_emergency_contact(
    contact_id: uuid.UUID,
    request: Request,
    data: EmergencyContactUpdate,
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> EmergencyContactDetailRead:
    """Update an emergency contact owned by the student.

    Returns 404 RESOURCE_NOT_FOUND if not owned by the student.
    Returns 422 VALIDATION_ERROR if a field is unknown or its format is invalid.
    On success, returns the updated contact and a confirmation message.
    """
    return await service.update_emergency_contact(
        db,
        actor_id=user.id,
        contact_id=contact_id,
        data=data,
        ip_address=client_ip_or_none(request),
    )


@router.delete(
    "/emergency-contacts/{contact_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    operation_id="delete_student_emergency_contact",
    summary="Delete Emergency Contact",
    dependencies=[Depends(require_permission(DELETE_EMERGENCY_CONTACT))],
)
async def delete_student_emergency_contact(
    contact_id: uuid.UUID,
    request: Request,
    response: Response,
    user: CurrentUser = Depends(require_student_session),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Delete an emergency contact owned by the student.

    Returns 404 RESOURCE_NOT_FOUND if not owned by the student.
    """
    await service.delete_emergency_contact(
        db,
        actor_id=user.id,
        contact_id=contact_id,
        ip_address=client_ip_or_none(request),
    )
    response.headers["X-Message"] = "Emergency contact deleted successfully."
