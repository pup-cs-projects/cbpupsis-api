"""Fixed values for the IAM domain.

ADMIN_GROUP is imported by both seed_iam and bootstrap_admin: bootstrap looks up
the group the seed creates, so they must be the same string, not two equal ones.

Column lengths are defined beside their columns in
``cbpupsis_database.models.iam`` and re-exported here, so a schema validates
against the number the column holds: one admitting more would be a 500 at INSERT
rather than a validation error.
"""

from __future__ import annotations

from cbpupsis_database.models.iam import (
    ACTION_MAX_LENGTH as ACTION_MAX_LENGTH,
)
from cbpupsis_database.models.iam import (
    DESCRIPTION_MAX_LENGTH as DESCRIPTION_MAX_LENGTH,
)
from cbpupsis_database.models.iam import (
    NAME_MAX_LENGTH as NAME_MAX_LENGTH,
)

MANAGE_IAM = "ManageIAM"
MANAGE_FEE_STRUCTURE = "ManageFeeStructure"
FEE_STRUCTURE_ADMIN = "FeeStructureAdmin"

#: The group bootstrap_admin promotes into. Must exist in seed_iam's GROUPS.
ADMIN_GROUP = "Admins"
SUPERADMIN_GROUP = "Superadmins"

#: Admin position groups from BR-AUTH-005.
ADVISOR_GROUP = "Advisor"
CHAIR_GROUP = "Chair"
DEAN_GROUP = "Dean"
REGISTRAR_GROUP = "Registrar"
FINANCE_GROUP = "Finance"

ADMIN_GROUPS = frozenset(
    {
        ADVISOR_GROUP,
        CHAIR_GROUP,
        DEAN_GROUP,
        REGISTRAR_GROUP,
        FINANCE_GROUP,
        ADMIN_GROUP,
    }
)

#: Faculty accounts join this group; it carries their section-reading grant.
FACULTY_GROUP = "Faculty"
#: Student accounts join this group. It carries no policy yet: the student
#: domains attach theirs as they are built.
STUDENT_GROUP = "Students"

ADMIN_POSITION_POLICIES: dict[str, tuple[str, ...]] = {
    "chairperson": (
        "GradeCorrectionAdmin",
        "AddDropRequestAdmin",
        "CatalogAdmin",
        "EnrollmentReportReader",
        "AcademicReportReader",
        "OverloadRequestReader",
        "FacultyEvaluationReader",
        "StandingAppealReader",
        "RecordsRequestReader",
        "ShiftRequestReader",
        "GradeAppealAdmin",
    ),
    "dean": (
        "GradeCorrectionAdmin",
        "AddDropRequestAdmin",
        "CatalogReader",
        "EnrollmentReportReader",
        "AcademicReportReader",
        "IncompleteCompletionAdmin",
        "OverloadRequestAdmin",
        "FacultyEvaluationReader",
        "StandingAppealAdmin",
        "RecordsRequestReader",
        "ShiftRequestAdmin",
        "GradeAppealReader",
    ),
    "registrar": (
        "AcademicCalendarAdmin",
        "GradeCorrectionAdmin",
        "AddDropRequestReader",
        "CatalogReader",
        "EnrollmentReportReader",
        "AcademicReportReader",
        "OverloadRequestReader",
        "StandingAppealReader",
        "RecordsRequestAdmin",
        "ShiftRequestAdmin",
        "GradeAppealReader",
    ),
    "finance": (FEE_STRUCTURE_ADMIN, "FinancialReportReader"),
}

SUPERADMIN_ACTIONS = frozenset(
    {
        "CreateUser",
        "ReadAllUser",
        "ManageUser",
        "ManageIAM",
        "ReadAllAuditEntry",
        "ReadAllNotification",
        "ManageNotificationDelivery",
        "ManageOverride",
        "RequestBackupRestore",
        "ApproveBackupRestore",
        "ReadSystemHealth",
    }
)
