"""Fixed values, permissions, states, and event names for shift requests."""

from __future__ import annotations

CREATE_SHIFT_REQUEST = "CreateShiftRequest"
READ_SHIFT_REQUEST = "ReadShiftRequest"
DECIDE_SHIFT_REQUEST = "DecideShiftRequest"

STATE_PENDING_RELEASE = "PENDING_RELEASE"
STATE_PENDING_ACCEPTANCE = "PENDING_ACCEPTANCE"
STATE_PENDING_REGISTRAR = "PENDING_REGISTRAR"
STATE_APPLIED = "APPLIED"
STATE_REJECTED = "REJECTED"

OPEN_STATES: frozenset[str] = frozenset(
    {
        STATE_PENDING_RELEASE,
        STATE_PENDING_ACCEPTANCE,
        STATE_PENDING_REGISTRAR,
    }
)
TERMINAL_STATES: frozenset[str] = frozenset({STATE_APPLIED, STATE_REJECTED})

DECISION_RELEASE = "RELEASE"
DECISION_ACCEPT = "ACCEPT"
DECISION_APPLY = "APPLY"
DECISION_REJECT = "REJECT"

VALID_DECISIONS: frozenset[str] = frozenset(
    {
        DECISION_RELEASE,
        DECISION_ACCEPT,
        DECISION_APPLY,
        DECISION_REJECT,
    }
)

SHIFT_REQUEST_FILED_ACTION = "shift_requests.filed"
SHIFT_REQUEST_RELEASED_ACTION = "shift_requests.released"
SHIFT_REQUEST_ACCEPTED_ACTION = "shift_requests.accepted"
SHIFT_REQUEST_APPLIED_ACTION = "shift_requests.applied"
SHIFT_REQUEST_REJECTED_ACTION = "shift_requests.rejected"

SHIFT_REQUEST_DECIDED_EVENT = "form.shift_request_decided"
