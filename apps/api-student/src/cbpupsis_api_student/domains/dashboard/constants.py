"""Fixed values and constants for the student dashboard domain."""

from __future__ import annotations

import re

#: Read your own dashboard (seeded by scripts/seed_iam.py for the student group).
READ_DASHBOARD = "ReadDashboard"

#: Empty state fallback messages (AC-101.5)
EMPTY_ANNOUNCEMENTS = "No announcements at this time."
EMPTY_EVENTS = "No upcoming events on the academic calendar."
EMPTY_RECENT_ACTIVITY = (
    "Your account activity will appear here once you begin using the portal."
)
EMPTY_CURRENT_TERM = "No academic term is set yet."
EMPTY_ENROLLMENT_NO_TERM = "There is no academic term to show enrollment for yet."
EMPTY_ENROLLMENT_NO_LOAD = (
    "Your curriculum has no prescribed load on record for this term, "
    "so your unit limit cannot be shown."
)

#: What a panel says when it could not be read (AC-STU-001.13).
PANEL_ERRORS = {
    "student": "We could not load your student details right now.",
    "current_term": "We could not load the current academic term right now.",
    "holds": "We could not check your holds right now.",
    "standing": "We could not load your academic standing right now.",
    "enrollment": "We could not load your enrollment summary right now.",
    "periods": "We could not load the enrollment periods right now.",
    "announcements": "We could not load announcements right now.",
    "events": "We could not load the academic calendar right now.",
    "recent_activity": "We could not load your recent activity right now.",
}

#: Pagination and bounded query limits
DASHBOARD_LIMIT_MIN = 1
DASHBOARD_LIMIT_MAX = 50
DEFAULT_LIMIT = 10

#: Format pattern for academic year query parameters (YYYY-YYYY)
YEAR_PATTERN = re.compile(r"^\d{4}-\d{4}$")

#: Validation error messages
ANNOUNCEMENT_LIMIT_ERROR_MESSAGE = "announcementLimit must be between 1 and 50."
EVENT_LIMIT_ERROR_MESSAGE = "eventLimit must be between 1 and 50."
ACTIVITY_LIMIT_ERROR_MESSAGE = "activityLimit must be between 1 and 50."
YEAR_FORMAT_ERROR_MESSAGE = "year parameter is malformed; expected YYYY-YYYY."
