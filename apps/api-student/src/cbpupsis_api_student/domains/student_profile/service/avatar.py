"""Avatar upload, re-encoding, and streaming (AC-STU-002.6, AC-STU-002.7)."""

from __future__ import annotations

import logging
import uuid
import warnings
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.student_profile.constants import (
    AVATAR_JPEG_QUALITY,
    AVATAR_MAX_BYTES,
    AVATAR_MAX_PIXELS,
    JPEG_MAGIC_PREFIX,
    MALWARE_SIGNATURES,
    PNG_MAGIC_PREFIX,
    SCRIPT_PREFIXES,
)
from cbpupsis_api_student.domains.student_profile.exceptions import (
    AvatarFileTooLargeError,
    AvatarUnsupportedMediaTypeError,
)
from cbpupsis_api_student.domains.student_profile.schemas import (
    AvatarUploadRead,
)
from cbpupsis_api_student.domains.student_profile.service._common import (
    stage_audit_row,
)
from cbpupsis_shared.domains.auth.exceptions import ResourceNotFoundError
from cbpupsis_shared.domains.users import client as users_client

logger = logging.getLogger(__name__)

_CONTENT_TYPE_TO_PILLOW_FORMAT: dict[str, str] = {
    "image/jpeg": "JPEG",
    "image/png": "PNG",
}

_IMAGE_DECODE_ERRORS = (
    UnidentifiedImageError,
    OSError,
    ValueError,
    KeyError,
    TypeError,
    SyntaxError,
    EOFError,
    IndexError,
    OverflowError,
    RecursionError,
    Image.DecompressionBombError,
    Image.DecompressionBombWarning,
)


def inspect_image_content_type(content: bytes) -> str:
    """Determine JPEG or PNG content type by magic-byte and structure inspection.

    Never trusts the filename extension or client-supplied Content-Type header
    (AC-STU-002.6, AC-STU-002.7).
    """
    if (
        len(content) >= 4
        and content.startswith(JPEG_MAGIC_PREFIX)
        and (content[3] == 0xFF or (0xC0 <= content[3] <= 0xFE))
    ):
        return "image/jpeg"
    if (
        len(content) >= 24
        and content.startswith(PNG_MAGIC_PREFIX)
        and content[12:16] == b"IHDR"
    ):
        return "image/png"
    raise AvatarUnsupportedMediaTypeError


def scan_avatar_bytes(content: bytes) -> None:
    """Scan uploaded avatar bytes for malware or embedded script payloads."""
    for prefix in SCRIPT_PREFIXES:
        if content.startswith(prefix):
            raise AvatarUnsupportedMediaTypeError

    lowered = content.lower()
    for sig in MALWARE_SIGNATURES:
        if sig.lower() in lowered:
            raise AvatarUnsupportedMediaTypeError


def reencode_avatar(content: bytes, *, content_type: str) -> bytes:
    """Decode and re-encode an accepted JPEG or PNG, stripping all metadata.

    Applies any EXIF orientation tag to the pixel array, then rebuilds a fresh
    image purely from raw pixel bytes so EXIF (including GPS), comments, ICC
    profiles, extra PNG chunks, extra animation frames, and bytes appended
    after the image end are never stored or served (AC-STU-002.6, AC-STU-002.7).
    """
    expected_format = _CONTENT_TYPE_TO_PILLOW_FORMAT.get(content_type)
    if expected_format is None:
        raise AvatarUnsupportedMediaTypeError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content), formats=[expected_format]) as picture:
                if picture.format != expected_format:
                    raise AvatarUnsupportedMediaTypeError
                width, height = picture.size
                if width <= 0 or height <= 0 or width * height > AVATAR_MAX_PIXELS:
                    raise AvatarUnsupportedMediaTypeError
                picture.load()
                has_png_transparency = "transparency" in picture.info
                oriented = ImageOps.exif_transpose(picture)

                if expected_format == "JPEG":
                    target_mode = "L" if oriented.mode == "L" else "RGB"
                elif "A" in oriented.mode or has_png_transparency:
                    target_mode = "RGBA"
                elif oriented.mode == "L":
                    target_mode = "L"
                else:
                    target_mode = "RGB"

                converted = (
                    oriented
                    if oriented.mode == target_mode
                    else oriented.convert(target_mode)
                )
                rebuilt = Image.frombytes(
                    converted.mode, converted.size, converted.tobytes()
                )
                output = BytesIO()
                if expected_format == "JPEG":
                    rebuilt.save(
                        output,
                        format="JPEG",
                        quality=AVATAR_JPEG_QUALITY,
                        optimize=True,
                    )
                else:
                    rebuilt.save(output, format="PNG", optimize=True)
                return output.getvalue()
    except AvatarUnsupportedMediaTypeError:
        raise
    except _IMAGE_DECODE_ERRORS as exc:
        raise AvatarUnsupportedMediaTypeError from exc


async def upload_avatar(
    db: AsyncSession,
    *,
    actor_id: uuid.UUID,
    content: bytes,
    ip_address: str | None = None,
) -> AvatarUploadRead:
    """Inspect, scan, re-encode, and store a student's profile picture."""
    if len(content) > AVATAR_MAX_BYTES:
        raise AvatarFileTooLargeError
    if not content:
        raise AvatarUnsupportedMediaTypeError

    content_type = inspect_image_content_type(content)
    scan_avatar_bytes(content)
    sanitized = reencode_avatar(content, content_type=content_type)

    user_profile = await users_client.get_user_profile(db, actor_id)
    student_profile = await users_client.get_student_profile(db, actor_id)
    if user_profile is None or student_profile is None:
        raise ResourceNotFoundError

    prior_avatar = user_profile.avatar_url

    try:
        avatar = await users_client.stage_replace_avatar(
            db, actor_id, content=sanitized, content_type=content_type
        )
        avatar_url = f"/api/v1/student/profile/avatar/{avatar.id}"
        await users_client.stage_update_user_profile(
            db, actor_id, avatar_url=avatar_url
        )
        stage_audit_row(
            db,
            action="student_profile.avatar_uploaded",
            actor_id=actor_id,
            target_type="student_profile",
            target_id=str(actor_id),
            field="avatarUrl",
            prior_value=prior_avatar,
            new_value=avatar_url,
            ip_address=ip_address,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        raise

    return AvatarUploadRead(
        avatarUrl=avatar_url,
        url=avatar_url,
        contentType=content_type,
        sizeBytes=len(sanitized),
    )


async def get_avatar_bytes(
    db: AsyncSession, *, actor_id: uuid.UUID, avatar_id: uuid.UUID
) -> tuple[bytes, str]:
    """Return the actor's own stored, scanned avatar image by id, or raise 404.

    Another student's picture answers 404 like a missing one, so an id cannot
    be used to tell whether someone else has a picture (RA 10173).
    """
    avatar = await users_client.get_avatar(db, avatar_id)
    if avatar is None or avatar.user_id != actor_id:
        raise ResourceNotFoundError
    scan_avatar_bytes(avatar.content)
    return avatar.content, avatar.content_type
