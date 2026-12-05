"""Avatar upload, inspection, and streaming business logic (AC-STU-002.6, .7)."""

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

#: Pillow formats accepted for each content type found from the magic bytes.
#: Many phone cameras write MPO, a JPEG with extra frames; only the first frame
#: is kept.
_PILLOW_FORMATS: dict[str, tuple[str, ...]] = {
    "image/jpeg": ("JPEG", "MPO"),
    "image/png": ("PNG",),
}

#: Errors Pillow raises for content it cannot decode, including a picture
#: larger than AVATAR_MAX_PIXELS or one Pillow itself flags as a bomb.
_DECODE_ERRORS = (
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


def _pixels_only(picture: Image.Image, content_type: str) -> Image.Image:
    """Return a new image holding only the picture's pixels, in a savable mode.

    A fresh image built from raw pixels has an empty info dict, so the encoder
    has no source metadata to copy (Pillow copies comments and ICC profiles
    from info when saving).
    """
    if content_type == "image/jpeg":
        if picture.mode not in {"L", "RGB"}:
            picture = picture.convert("RGB")
    elif picture.mode not in {"L", "RGB", "RGBA"} or "transparency" in picture.info:
        # Palette, 16-bit, and transparency-keyed pictures become RGBA so their
        # transparency survives without carrying the source's chunks along.
        picture = picture.convert("RGBA")
    return Image.frombytes(picture.mode, picture.size, picture.tobytes())


def reencode_avatar(content: bytes, content_type: str) -> bytes:
    """Decode the picture and encode its pixels again in the same format.

    Only the pixels survive: EXIF (camera, GPS), comments, ICC profiles, extra
    PNG chunks, extra frames, and bytes after the image end are all dropped.
    Content that claims to be JPEG or PNG but does not decode is refused with
    415, so nothing is saved (AC-STU-002.7).
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(
                BytesIO(content), formats=_PILLOW_FORMATS[content_type]
            ) as picture:
                width, height = picture.size
                if width * height > AVATAR_MAX_PIXELS:
                    raise AvatarUnsupportedMediaTypeError
                picture.load()
                # Apply the camera's rotation before its EXIF is dropped, so a
                # portrait photo is not stored sideways.
                upright = ImageOps.exif_transpose(picture)
            clean = _pixels_only(upright, content_type)
    except _DECODE_ERRORS as exc:
        raise AvatarUnsupportedMediaTypeError from exc

    out = BytesIO()
    if content_type == "image/jpeg":
        clean.save(out, format="JPEG", quality=AVATAR_JPEG_QUALITY)
    else:
        clean.save(out, format="PNG")
    return out.getvalue()


def scan_avatar_bytes(content: bytes) -> None:
    """Scan uploaded avatar bytes for malware or embedded script payloads."""
    for prefix in SCRIPT_PREFIXES:
        if content.startswith(prefix):
            raise AvatarUnsupportedMediaTypeError

    lowered = content.lower()
    for sig in MALWARE_SIGNATURES:
        if sig.lower() in lowered:
            raise AvatarUnsupportedMediaTypeError


async def upload_avatar(
    db: AsyncSession,
    *,
    actor_id: uuid.UUID,
    content: bytes,
    ip_address: str | None = None,
) -> AvatarUploadRead:
    """Inspect, re-encode, and store a student's profile picture.

    Only the re-encoded pixels are stored, never the uploaded bytes
    (AC-STU-002.6, AC-STU-002.7).
    """
    if len(content) > AVATAR_MAX_BYTES:
        raise AvatarFileTooLargeError
    if not content:
        raise AvatarUnsupportedMediaTypeError

    content_type = inspect_image_content_type(content)
    scan_avatar_bytes(content)
    content = reencode_avatar(content, content_type)

    user_profile = await users_client.get_user_profile(db, actor_id)
    student_profile = await users_client.get_student_profile(db, actor_id)
    if user_profile is None or student_profile is None:
        raise ResourceNotFoundError

    prior_avatar = user_profile.avatar_url

    try:
        avatar = await users_client.stage_replace_avatar(
            db, actor_id, content=content, content_type=content_type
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
        sizeBytes=len(content),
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
