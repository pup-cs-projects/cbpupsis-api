"""The shared shape of every CBPUPSIS email: subject prefix, greeting, sign-off.

One module so every message reads the same way (the BA-approved template set
in "CBPUPSIS Privacy Policy, Terms of Use, and Email Templates"), and so a
change to the house style is one edit:

- the subject starts with ``[CBPUPSIS]`` (``[CBPUPSIS Alert]`` for a lockout,
  ``[CBPUPSIS URGENT]`` for an Incomplete deadline reminder);
- the body opens with "Dear <name>," when the name is known;
- details are short "- Label: value" lines;
- a link sits on its own line after a short label, never inside a sentence,
  because these are plain-text emails;
- the last line names the office the message comes from.

Plain text only, no emojis, and no em dashes. Durations are formatted from
the settings that enforce them, so the wording can never drift from what the
system does.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta, timezone

SUBJECT_PREFIX = "[CBPUPSIS]"
ALERT_PREFIX = "[CBPUPSIS Alert]"
URGENT_PREFIX = "[CBPUPSIS URGENT]"

#: Placeholder support address until ICTO confirms a dedicated one.
SUPPORT_EMAIL = "icto@pup.edu.ph"

ICTO = "PUP Information and Communications Technology Office (ICTO)"
REGISTRAR = (
    "Office of the University Registrar, Polytechnic University of the Philippines"
)
VPAA = (
    "Office of the Vice President for Academic Affairs, "
    "Polytechnic University of the Philippines"
)
ACCOUNTING = "Accounting Department, Polytechnic University of the Philippines"
DEANS_OFFICE = "Office of the College Dean, Polytechnic University of the Philippines"

MANILA = timezone(timedelta(hours=8))


def subject(text: str, *, prefix: str = SUBJECT_PREFIX) -> str:
    """Return ``text`` behind the house prefix."""
    return f"{prefix} {text}"


def greeting(name: str | None) -> str:
    """Return "Dear <name>," or a neutral opening when no name is known."""
    cleaned = (name or "").strip()
    return f"Dear {cleaned}," if cleaned else "Good day,"


def details(rows: Iterable[tuple[str, object | None]]) -> str:
    """Return "- Label: value" lines, skipping rows with no value."""
    return "\n".join(
        f"- {label}: {value}" for label, value in rows if value not in (None, "")
    )


def link(label: str, url: str) -> str:
    """Return a short label with the link on its own line below it."""
    return f"{label}:\n{url}"


def compose(name: str | None, *blocks: str | None, sign_off: str) -> str:
    """Join the greeting, the non-empty blocks, and the sign-off."""
    parts = [greeting(name), *(b.strip() for b in blocks if b and b.strip())]
    parts.append(sign_off)
    return "\n\n".join(parts)


def duration(minutes: int) -> str:
    """Return a human duration for ``minutes``: "15 minutes", "24 hours", "7 days"."""
    if minutes % 1440 == 0 and minutes > 2880:
        days = minutes // 1440
        return f"{days} days"
    if minutes % 60 == 0:
        hours = minutes // 60
        return "1 hour" if hours == 1 else f"{hours} hours"
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def manila_time(value: datetime) -> str:
    """Return ``value`` in Philippine time: "December 18, 2026, 3:05 PM (PHT)"."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    local = value.astimezone(MANILA)
    hour = local.hour % 12 or 12
    meridiem = "AM" if local.hour < 12 else "PM"
    return (
        f"{local:%B} {local.day}, {local.year}, "
        f"{hour}:{local.minute:02d} {meridiem} (PHT)"
    )


def long_date(value: datetime) -> str:
    """Return the Philippine calendar date of ``value``: "December 18, 2026"."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    local = value.astimezone(MANILA)
    return f"{local:%B} {local.day}, {local.year}"


def term_label(academic_year: object, semester: object) -> str:
    """Return "First Semester, A.Y. 2026-2027" for a term's year and semester."""
    name = str(semester or "").strip().replace("_", " ")
    if name.isupper():
        name = name.title()
    if name and "semester" not in name.lower() and "summer" not in name.lower():
        name = f"{name} Semester"
    year = str(academic_year or "").strip()
    if name and year:
        return f"{name}, A.Y. {year}"
    return name or (f"A.Y. {year}" if year else "the term")
