"""Fixed values for the Superadmin monitoring domain (US-ADM-003).

The permission name is also declared, independently, in ``scripts/seed_iam.py``;
``tests/domains/iam/test_permission_constants.py`` compares the two copies.
"""

from __future__ import annotations

import re

READ_SYSTEM_HEALTH = "ReadSystemHealth"

#: Windows of the summary's uptime figures, in seconds.
DAY_SECONDS = 24 * 60 * 60
MONTH_SECONDS = 30 * DAY_SECONDS

#: Window of the summary's latency percentiles and 5xx rate, in seconds.
SUMMARY_WINDOW_SECONDS = DAY_SECONDS

#: The error log's default window when ``from`` is omitted, and its widest.
ERROR_DEFAULT_WINDOW_SECONDS = 7 * DAY_SECONDS
ERROR_MAX_WINDOW_SECONDS = MONTH_SECONDS

#: Logs Insights returns at most this many rows, so offset + limit is capped.
ERROR_MAX_ROWS = 10_000
ERROR_PAGE_MAX = 200

#: Responses at or above this status are errors in the error log.
ERROR_MIN_STATUS = 400

#: How far back the recent alerts reach.
ALERT_HISTORY_SECONDS = MONTH_SECONDS

#: An error code as the API emits them. Checked before a code reaches a query.
ERROR_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_]{1,64}$")

#: Request ids the middleware generates. Anything else came from a client's
#: ``X-Request-ID`` header and is not shown, since it could carry personal data.
REQUEST_ID_PATTERN = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
)

#: Values never shown in the error log even if a log line carried one: student
#: numbers and employee ids (YYYY-NNNNN-XX-N), and email addresses.
PERSONAL_DATA_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\d{4}-\d{5}-[A-Za-z]{2}-\d"),
    re.compile(r"[^\s@/]+@[^\s@/]+\.[^\s@/]+"),
)
REDACTED = "[redacted]"

#: CloudWatch alarm states.
ALARM_STATE = "ALARM"
OK_STATE = "OK"
