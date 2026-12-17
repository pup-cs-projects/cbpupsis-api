"""The synthetic students both load scripts agree on.

Kept free of application imports so the load runner never loads settings or
touches a database: it only needs to know which credentials the seed created.

Every value is obviously synthetic. Student numbers use the year 2099 and the
campus code ``LT`` (load test), which no real PUP record carries, and emails
are on example.com, which RFC 2606 reserves and never delivers.
"""

from __future__ import annotations

from datetime import date

DEFAULT_PASSWORD = "LoadTestPassword123!"
BIRTHDATE = date(2005, 1, 15)
#: Five digits in the student number, so at most this many synthetic students.
MAX_STUDENTS = 99_999


def student_number(index: int) -> str:
    """Student number of synthetic student ``index`` (1-based)."""
    _check(index)
    return f"2099-{index:05d}-LT-0"


def student_email(index: int) -> str:
    """Email of synthetic student ``index`` (1-based)."""
    _check(index)
    return f"load-student-{index:05d}@example.com"


def _check(index: int) -> None:
    if not 1 <= index <= MAX_STUDENTS:
        raise ValueError(f"student index must be 1..{MAX_STUDENTS}, got {index}")
