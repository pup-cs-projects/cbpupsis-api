"""Constants for the records requests domain (US-FORM-005)."""

from __future__ import annotations

from cbpupsis_database.models.records_requests import (
    PURPOSE_MAX_LENGTH as PURPOSE_MAX_LENGTH,
)
from cbpupsis_database.models.records_requests import (
    REMARKS_MAX_LENGTH as REMARKS_MAX_LENGTH,
)
from cbpupsis_database.models.records_requests import (
    REQUEST_TYPE_MAX_LENGTH as REQUEST_TYPE_MAX_LENGTH,
)
from cbpupsis_database.models.records_requests import (
    STATE_MAX_LENGTH as STATE_MAX_LENGTH,
)

CREATE_RECORDS_REQUEST = "CreateRecordsRequest"
READ_RECORDS_REQUEST = "ReadRecordsRequest"
ISSUE_RECORDS = "IssueRecords"

TYPE_TRANSCRIPT = "TRANSCRIPT"
TYPE_HONORABLE_DISMISSAL = "HONORABLE_DISMISSAL"
REQUEST_TYPES: frozenset[str] = frozenset({TYPE_TRANSCRIPT, TYPE_HONORABLE_DISMISSAL})

STATE_PENDING_CLEARANCE = "PENDING_CLEARANCE"
STATE_ISSUED = "ISSUED"
STATE_REJECTED = "REJECTED"

DECISION_ISSUE = "ISSUE"
DECISION_REJECT = "REJECT"

AUDIT_ACTION_ISSUED = "records_request.issued"
AUDIT_ACTION_REJECTED = "records_request.rejected"
