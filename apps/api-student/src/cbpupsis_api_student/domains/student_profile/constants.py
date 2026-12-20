"""Fixed values for the student_profile domain (US-STU-002)."""

from __future__ import annotations

import re
from zoneinfo import ZoneInfo

#: ``ReadProfile`` and ``UpdateProfile`` live in the users domain's constants.
CREATE_EMERGENCY_CONTACT = "CreateEmergencyContact"
UPDATE_EMERGENCY_CONTACT = "UpdateEmergencyContact"
DELETE_EMERGENCY_CONTACT = "DeleteEmergencyContact"

PETITION_ROUTE = "/api/v1/student/petitions/record-correction"

#: 2 MB upload ceiling (AC-STU-002.6, AC-STU-002.7).
AVATAR_MAX_BYTES = 2 * 1024 * 1024

#: The limit as people read it, for error messages and the API reference.
AVATAR_MAX_LABEL = "2 MB"

#: Content types a profile picture may have, judged from its bytes.
AVATAR_ACCEPTED_FORMATS: tuple[str, ...] = ("image/jpeg", "image/png")

#: Largest picture decoded, in pixels (6000 x 4000). A small file can declare a
#: huge canvas (a decompression bomb), so the size is checked before decoding.
AVATAR_MAX_PIXELS = 24_000_000

#: JPEG quality used when an accepted picture is re-encoded.
AVATAR_JPEG_QUALITY = 90

#: Philippine mobile number shape: +639XXXXXXXXX or 09XXXXXXXXX (AC-102.4).
PHILIPPINE_MOBILE_PATTERN = re.compile(r"^(?:\+639|09)\d{9}$")

#: Basic email shape check paired with EmailStr validation (AC-102.4).
EMAIL_SHAPE_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

#: Audit timestamps are recorded in UTC+8 (Asia/Manila) per issue #95.
MANILA_TZ = ZoneInfo("Asia/Manila")

JPEG_MAGIC_PREFIX = b"\xff\xd8\xff"
PNG_MAGIC_PREFIX = b"\x89PNG\r\n\x1a\n"

#: Known malware / script payloads refused by the upload scanner.
MALWARE_SIGNATURES: tuple[bytes, ...] = (
    b"X5O!P%@AP[4\\ZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*",
    b"<?php",
    b"<script",
)

#: Shell script shebang prefixes refused at file start.
SCRIPT_PREFIXES: tuple[bytes, ...] = (b"#!",)

#: Master demographic and academic fields locked against self-service edits
#: (BR-STAT-004, AC-STU-002.3), by the names the profile read returns.
LOCKED_FIELDS: frozenset[str] = frozenset(
    {
        "studentId",
        "firstName",
        "middleName",
        "lastName",
        "birthdate",
        "gender",
        "civilStatus",
        "program",
        "programCode",
        "catalogYear",
        "yearLevel",
        "enrollmentStatus",
    }
)

#: The ``UserProfile`` column behind each editable profile field.
EDITABLE_FIELD_COLUMNS: dict[str, str] = {
    "phone": "phone_number",
    "emailAddress": "personal_email",
    "permanentAddress": "home_address",
    "currentAddress": "current_address",
}

#: How the audit trail masks each personal field (BR-AUTH-007). Any other field
#: is hidden whole unless it is listed in AUDIT_PLAIN_FIELDS.
AUDIT_PHONE_FIELDS: frozenset[str] = frozenset({"phone"})
AUDIT_EMAIL_FIELDS: frozenset[str] = frozenset({"email", "emailAddress"})

#: Fields that are not personal data, so the audit trail keeps them as they are.
AUDIT_PLAIN_FIELDS: frozenset[str] = frozenset(
    {"id", "isPrimary", "relationship", "avatarUrl"}
)
