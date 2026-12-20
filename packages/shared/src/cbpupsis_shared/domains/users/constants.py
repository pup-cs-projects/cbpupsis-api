"""Fixed values for the users domain.

Column lengths are defined beside their columns in
``cbpupsis_database.models.users`` and re-exported here, so a schema validates
against the number the column holds: one admitting more would be a 500 at INSERT
rather than a validation error.
"""

from __future__ import annotations

import enum
import re

from cbpupsis_database.models.users import (
    ACADEMIC_RANK_MAX_LENGTH as ACADEMIC_RANK_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    AVATAR_URL_MAX_LENGTH as AVATAR_URL_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    COLLEGE_MAX_LENGTH as COLLEGE_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    DEPARTMENT_MAX_LENGTH as DEPARTMENT_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    DISPLAY_NAME_MAX_LENGTH as DISPLAY_NAME_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    FULL_NAME_MAX_LENGTH as FULL_NAME_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    INSTITUTIONAL_ID_MAX_LENGTH as INSTITUTIONAL_ID_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    LOCALE_MAX_LENGTH as LOCALE_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    OFFICE_HOURS_MAX_LENGTH as OFFICE_HOURS_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    OFFICE_LOCATION_MAX_LENGTH as OFFICE_LOCATION_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    PHONE_NUMBER_MAX_LENGTH as PHONE_NUMBER_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    PROFILE_NAME_MAX_LENGTH as PROFILE_NAME_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    QUALIFICATIONS_MAX_LENGTH as QUALIFICATIONS_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    TIMEZONE_MAX_LENGTH as TIMEZONE_MAX_LENGTH,
)
from cbpupsis_database.models.users import (
    AdminPosition as AdminPosition,
)
from cbpupsis_shared.domains.iam.constants import (
    ADMIN_GROUPS,
    ADVISOR_GROUP,
    CHAIR_GROUP,
    DEAN_GROUP,
    FACULTY_GROUP,
    FINANCE_GROUP,
    REGISTRAR_GROUP,
    STUDENT_GROUP,
    SUPERADMIN_GROUP,
)


class AccountRole(enum.StrEnum):
    """The ``role`` a Superadmin gives a new account, one per CSV row."""

    student = "student"
    faculty = "faculty"
    admin_registrar = "admin_registrar"
    admin_finance = "admin_finance"
    admin_chairperson = "admin_chairperson"
    admin_dean = "admin_dean"
    admin_advisor = "admin_advisor"


#: The Admin position each Admin account role carries.
ADMIN_ROLE_POSITIONS: dict[AccountRole, AdminPosition] = {
    AccountRole.admin_registrar: AdminPosition.registrar,
    AccountRole.admin_finance: AdminPosition.finance,
    AccountRole.admin_chairperson: AdminPosition.chairperson,
    AccountRole.admin_dean: AdminPosition.dean,
    AccountRole.admin_advisor: AdminPosition.advisor,
}

#: The IAM group matching each Admin position (BR-AUTH-005).
POSITION_GROUPS: dict[AdminPosition, str] = {
    AdminPosition.advisor: ADVISOR_GROUP,
    AdminPosition.chairperson: CHAIR_GROUP,
    AdminPosition.dean: DEAN_GROUP,
    AdminPosition.registrar: REGISTRAR_GROUP,
    AdminPosition.finance: FINANCE_GROUP,
}

#: Positions whose data reach is the whole institution, so they hold neither a
#: department nor a college. Read by every scope check, so a new position is
#: added here once.
INSTITUTION_WIDE_POSITIONS: frozenset[AdminPosition] = frozenset(
    {AdminPosition.registrar, AdminPosition.finance}
)


class UserListRole(enum.StrEnum):
    """The role a row of the user list carries, and the values its filter takes."""

    STUDENT = "STUDENT"
    FACULTY = "FACULTY"
    ADMIN = "ADMIN"
    SUPERADMIN = "SUPERADMIN"


#: The IAM groups behind each listed role, most privileged first. An account in
#: several groups shows (and filters) as the first role that matches, the same
#: order the auth domain uses to pick an account's portal.
LIST_ROLE_GROUPS: tuple[tuple[UserListRole, frozenset[str]], ...] = (
    (UserListRole.SUPERADMIN, frozenset({SUPERADMIN_GROUP})),
    (UserListRole.ADMIN, ADMIN_GROUPS),
    (UserListRole.FACULTY, frozenset({FACULTY_GROUP})),
    (UserListRole.STUDENT, frozenset({STUDENT_GROUP})),
)

#: Rows read per query while streaming the CSV export, so a 15,000 account
#: export never holds one giant ``IN`` list or result set.
USER_EXPORT_BATCH_SIZE = 500

#: The CSV export's header row (AC-ADM-002.9: name, id, role, and status).
USER_EXPORT_COLUMNS: tuple[str, ...] = ("name", "institutionalId", "role", "status")

#: Rows rewritten per commit when personal data moves to a new key.
PII_BATCH_SIZE = 200

#: The audit action one CSV export of the user list records.
USER_EXPORTED_ACTION = "user.exported"


#: The fields each account role must supply, beyond names, email, and role.
ROLE_REQUIRED_FIELDS: dict[AccountRole, tuple[str, ...]] = {
    AccountRole.student: ("institutional_id", "birthdate", "program", "year_level"),
    AccountRole.faculty: ("institutional_id", "department"),
    AccountRole.admin_registrar: (),
    AccountRole.admin_finance: (),
    AccountRole.admin_chairperson: ("department",),
    AccountRole.admin_dean: ("college",),
    AccountRole.admin_advisor: (),
}

YEAR_LEVEL_MIN = 1
YEAR_LEVEL_MAX = 6

READ_ALL_USER = "ReadAllUser"
#: Administering accounts rather than records: deactivate and reactivate anyone.
#: Deliberately does NOT cover deletion, which stays self-service and
#: password-confirmed — see users/service.py::delete_own_account.
MANAGE_USER = "ManageUser"
READ_PROFILE = "ReadProfile"
UPDATE_PROFILE = "UpdateProfile"


#: E.164: a leading +, then 8-15 digits, first non-zero.
E164_PATTERN = re.compile(r"^\+[1-9]\d{7,14}$")
#: BCP 47 language tag, e.g. "en", "en-US", "zh-Hant-TW".
LOCALE_PATTERN = re.compile(r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")

#: Kept small on purpose: every field here stands between a new user and the
#: product. Extend it against a real requirement.
REQUIRED_ONBOARDING_FIELDS: tuple[str, ...] = ("display_name", "timezone")

#: Named explicitly so a new column on User is not editable by accident just
#: because a schema grew a matching field.
EDITABLE_PROFILE_FIELDS: frozenset[str] = frozenset(
    {
        "full_name",
        "display_name",
        "bio",
        "avatar_url",
        "timezone",
        "locale",
        "phone_number",
    }
)
