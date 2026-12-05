"""No notification body carries a grade, a balance, or a birthdate (BR-AUTH-007).

Every notification body can go out by email through Resend, a third-party
processor under RA 10173, so the sensitive values stay in the portal.
"""

from __future__ import annotations

import re

import pytest

from cbpupsis_core.events import Event
from cbpupsis_shared.domains.notifications.templates import MESSAGES_BY_EVENT, render

SENSITIVE_PAYLOAD = {
    "proposed_mark": "1.75",
    "current_mark": "1.75",
    "mark": "1.75",
    "final_mark": "1.75",
    "grade": "1.75",
    "balance": "98765.43",
    "amount": "98765.43",
    "outstanding_balance": "98765.43",
    "birthdate": "2004-03-21",
    "birth_date": "2004-03-21",
    "course_code": "COMP 101",
    "section_name": "BSCS 1-1",
    "state": "ENDORSED",
    "remarks": "Reviewed.",
}
SENSITIVE_VALUES = ("1.75", "98765.43", "2004-03-21")
MARK_PATTERN = re.compile(r"\b[1-5]\.\d{2}\b")


@pytest.mark.parametrize("event_name", sorted(MESSAGES_BY_EVENT))
def test_rendered_body_has_no_grade_balance_or_birthdate(event_name: str) -> None:
    rendered = render(Event(event_name, dict(SENSITIVE_PAYLOAD)))

    for value in SENSITIVE_VALUES:
        assert value not in rendered.body, f"{event_name} body leaks {value}"
        assert value not in rendered.title, f"{event_name} title leaks {value}"


@pytest.mark.parametrize("event_name", sorted(MESSAGES_BY_EVENT))
def test_static_body_has_no_mark(event_name: str) -> None:
    title, body = MESSAGES_BY_EVENT[event_name]

    assert not MARK_PATTERN.search(body), f"{event_name} static body names a mark"
    assert not MARK_PATTERN.search(title), f"{event_name} static title names a mark"


@pytest.mark.parametrize("state", ["ENDORSED", "REJECTED"])
def test_inc_completion_decided_points_to_portal_without_mark(state: str) -> None:
    rendered = render(
        Event(
            "grading.inc_completion_decided",
            {"state": state, "course_code": "COMP 101", "proposed_mark": "1.25"},
        )
    )

    assert "1.25" not in rendered.body
    assert "COMP 101" in rendered.body


def test_inc_expired_points_to_portal_without_mark() -> None:
    rendered = render(Event("grading.inc_expired", {"course_code": "COMP 101"}))

    assert "5.00" not in rendered.body
    assert "portal" in rendered.body
