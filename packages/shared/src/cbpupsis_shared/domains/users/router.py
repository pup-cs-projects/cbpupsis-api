"""HTTP layer for the users domain.

Thin by design: endpoints parse the request, delegate to the service, and shape
the response.

Note the two kinds of protection in use here, which are not interchangeable:

- ``/me`` needs only authentication — the user id comes from the token, so
  there is no way to address someone else's record.
- ``/{user_id}`` needs authorization, because the id is caller-supplied. It
  demands the ``ReadAllUser`` permission *or* self-ownership; a permission check
  alone would let any authenticated user read every profile.

Two routers, mounted by role. ``router`` holds ``/me`` and is served by every
app. ``management_router`` holds everything aimed at another account (create,
list, export, read by id, deactivate, reactivate, reissue a temporary password)
and is served by the admin app alone, beside the CSV import
(``cbpupsis_api_admin.domains.user_import``): only a Superadmin may call it, so
the student and faculty apps do not expose it at all.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.pagination import Page
from cbpupsis_database.session import get_db
from cbpupsis_shared.domains.auth import client as auth_client
from cbpupsis_shared.domains.auth.dependencies import (
    CurrentUser,
    get_current_user,
    require_superadmin_session,
)
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.dependencies import require_permission
from cbpupsis_shared.domains.users import service as users_service
from cbpupsis_shared.domains.users.constants import MANAGE_USER, READ_ALL_USER
from cbpupsis_shared.domains.users.schemas import (
    AccountCreate,
    DeleteAccountRequest,
    UserListItem,
    UserRead,
    UserUpdate,
)

#: Your own account. Every app serves it: any role reads and edits only itself.
router = APIRouter()
#: Other people's accounts: create, list, read, deactivate, reactivate, reissue.
#: Only the admin app serves it, beside ``/admin/users/import``, because only a
#: Superadmin may call any of it. ``tests/core/test_architecture.py`` fails if
#: the student or faculty app mounts a Superadmin-only route.
management_router = APIRouter()


@management_router.post(
    "", response_model=UserRead, status_code=status.HTTP_201_CREATED
)
async def create_user(
    data: AccountCreate,
    user: CurrentUser = Depends(require_superadmin_session),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Create one account. Superadmin only.

    The account is verified on creation and is mailed a temporary password,
    which it must replace at first sign-in. 409 ``USER_ALREADY_EXISTS`` for a
    taken email or institutional id; 422 for fields the role requires, or an
    unknown program.
    """
    record = await auth_client.create_account(db, actor_id=user.id, account=data)
    return UserRead.model_validate(record)


@management_router.post(
    "/{user_id}/reissue-temporary-password",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def reissue_temporary_password(
    user_id: uuid.UUID,
    user: CurrentUser = Depends(require_superadmin_session),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Mail a new temporary password and end every session. Superadmin only.

    The way out of an expired or lost temporary password. 404 for a missing or
    inactive account.
    """
    await auth_client.reissue_temporary_password(db, actor_id=user.id, user_id=user_id)


async def _attach_iam(db: AsyncSession, user_id: uuid.UUID, dto: UserRead) -> UserRead:
    group = await iam_service.get_user_primary_group(db, user_id)
    permissions = sorted(await iam_service.get_effective_permissions(db, user_id))
    dto.group = group
    dto.permissions = permissions
    dto.page_permissions = permissions
    return dto


@router.get("/me", response_model=UserRead)
async def read_me(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Return the authenticated user's own profile, group, and permissions."""
    record = await users_service.get_by_id(db, user.id)
    return await _attach_iam(db, user.id, UserRead.model_validate(record))


@router.patch("/me", response_model=UserRead)
async def update_me(
    data: UserUpdate,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Update the authenticated user's own profile.

    A true partial update: ``exclude_unset=True`` passes on only the fields the
    client actually sent, so omitting one leaves it unchanged while sending it
    as ``null`` clears it. Dumping the whole model instead would blank every
    field the client did not mention.
    """
    record = await users_service.update_profile(
        db, user.id, **data.model_dump(exclude_unset=True)
    )
    return await _attach_iam(db, user.id, UserRead.model_validate(record))


@router.post("/me/complete-onboarding", response_model=UserRead)
async def complete_onboarding(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Mark the authenticated user's onboarding as finished.

    422 listing the missing fields if the required profile data is not yet set.
    Idempotent: calling it again keeps the original completion timestamp.
    """
    record = await users_service.complete_onboarding(db, user.id)
    return await _attach_iam(db, user.id, UserRead.model_validate(record))


@router.post("/me/deactivate", status_code=status.HTTP_204_NO_CONTENT)
async def deactivate_me(
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Deactivate the authenticated user's own account.

    Reversible: nothing is erased, and an operator can reactivate the account.
    All refresh tokens are revoked, so every session ends immediately.
    """
    await users_service.deactivate_own_account(db, user.id)


@router.delete("/me", status_code=status.HTTP_204_NO_CONTENT)
async def delete_me(
    data: DeleteAccountRequest,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    """Soft-delete the authenticated user's own account.

    Requires the account password — a stolen access token must not be enough to
    delete an account. The row survives so records referencing it are not
    orphaned, but every identifying field is scrubbed and all sessions revoked.
    401 if the password is wrong.
    """
    await users_service.delete_own_account(db, user.id, data.password)


_ROLE_FILTER_DESCRIPTION = (
    "Filter by role: STUDENT, FACULTY, ADMIN, or SUPERADMIN (case-insensitive). "
    "Omit for every role. Anything else is 422 VALIDATION_ERROR."
)


@management_router.get("", response_model=Page[UserListItem])
async def list_users(
    role: str | None = Query(default=None, description=_ROLE_FILTER_DESCRIPTION),
    is_active: bool | None = Query(
        default=None, description="Filter by account status. Omit for both."
    ),
    is_verified: bool | None = Query(
        default=None, description="Filter by email verification. Omit for both."
    ),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    user: CurrentUser = Depends(require_permission(READ_ALL_USER)),
    db: AsyncSession = Depends(get_db),
) -> Page[UserListItem]:
    """List user accounts, newest first. Requires ``ReadAllUser``.

    Every filter is optional: omitting one returns accounts in either state,
    which is what makes "everyone" and "only the unverified" the same endpoint.
    Each row adds ``name``, ``institutional_id``, and ``role``.
    """
    return await users_service.list_users_for(
        db,
        viewer_id=user.id,
        limit=limit,
        offset=offset,
        is_active=is_active,
        is_verified=is_verified,
        role=role,
    )


@management_router.get(
    "/export",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}}},
)
async def export_users(
    role: str | None = Query(default=None, description=_ROLE_FILTER_DESCRIPTION),
    is_active: bool | None = Query(
        default=None, description="Filter by account status. Omit for both."
    ),
    is_verified: bool | None = Query(
        default=None, description="Filter by email verification. Omit for both."
    ),
    user: CurrentUser = Depends(require_permission(READ_ALL_USER)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Export every account the same filters list, as CSV. Requires ``ReadAllUser``.

    Exactly the rows ``GET /admin/users`` returns for the same filters, in the
    same order, without paging. Columns: ``name``, ``institutionalId``,
    ``role``, ``status`` (``Active`` or ``Inactive``). Writes one audit row.
    """
    content = await users_service.export_users_csv_for(
        db,
        viewer_id=user.id,
        is_active=is_active,
        is_verified=is_verified,
        role=role,
    )
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="users.csv"',
            "Cache-Control": "private, no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@management_router.post("/{user_id}/deactivate", response_model=UserRead)
async def deactivate_user(
    user_id: uuid.UUID,
    user: CurrentUser = Depends(require_permission(MANAGE_USER)),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Suspend another user's account. Requires ``ManageUser``.

    Reversible, and every session is revoked immediately. Deliberately not a
    DELETE: account deletion stays self-service and password-confirmed, because
    an administrator cannot supply the password that authorizes it.

    422 if the caller aims it at themselves — see the service for why.
    """
    record = await users_service.deactivate_as_admin(
        db, actor_id=user.id, user_id=user_id
    )
    return UserRead.model_validate(record)


@management_router.post("/{user_id}/reactivate", response_model=UserRead)
async def reactivate_user(
    user_id: uuid.UUID,
    user: CurrentUser = Depends(require_permission(MANAGE_USER)),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Restore a suspended account. Requires ``ManageUser``.

    422 on a deleted account: deletion scrubs the identity, so there is nothing
    left to restore.
    """
    record = await users_service.reactivate_as_admin(
        db, actor_id=user.id, user_id=user_id
    )
    return UserRead.model_validate(record)


@management_router.get("/{user_id}", response_model=UserRead)
async def read_user(
    user_id: uuid.UUID,
    user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> UserRead:
    """Return another user's profile.

    Allowed when the caller holds ``ReadAllUser`` or is asking about themselves.
    This object-level check cannot be expressed by ``require_permission`` alone,
    which answers only "may they read users in general?" — see
    ``cbpupsis_api_student.domains.items.service`` for the same pattern on owned
    resources.
    """
    record = await users_service.get_profile_for(db, viewer_id=user.id, user_id=user_id)
    return UserRead.model_validate(record)
