"""No email body carries a grade or a birthdate; amounts only where decided.

Every notification body can go out by email through Resend, a third-party
processor under RA 10173 (BR-AUTH-007). Grades and birthdates never appear in
any email. Balances and amounts appear only in the payment receipt and payment
overdue emails, by product decision for US-ADM-004 (AC-ADM-004.3 and .4), and
those go only to the student's own address.
"""

from __future__ import annotations

import re

import pytest

from cbpupsis_core.events import Event
from cbpupsis_shared.domains.notifications import student_emails
from cbpupsis_shared.domains.notifications.constants import (
    ACCOUNT_OVERDUE_EVENT,
    PAYMENT_OVERDUE_EMAIL,
    PAYMENT_RECEIPT_EMAIL,
    PAYMENT_SETTLED_EVENT,
)
from cbpupsis_shared.domains.notifications.templates import MESSAGES_BY_EVENT, render

SENSITIVE_PAYLOAD = {
    "user_id": "6f1d2c3b-0000-4000-8000-0000000000aa",
    "proposed_mark": "1.75",
    "current_mark": "1.75",
    "mark": "1.75",
    "final_mark": "1.75",
    "grade": "1.75",
    "balance": "98765.43",
    "new_balance": "98765.43",
    "amount": "98765.43",
    "outstanding_balance": "98765.43",
    "birthdate": "2004-03-21",
    "birth_date": "2004-03-21",
    "course_code": "COMP 101",
    "section_name": "BSCS 1-1",
    "section_id": "6f1d2c3b-0000-4000-8000-0000000000ab",
    "enrollment_id": "6f1d2c3b-0000-4000-8000-0000000000ac",
    "payment_id": "6f1d2c3b-0000-4000-8000-0000000000ad",
    "billing_account_id": "6f1d2c3b-0000-4000-8000-0000000000ae",
    "reference": "XND-REF-0001",
    "due_date": "2026-12-01",
    "state": "ENDORSED",
    "remarks": "Reviewed.",
}
#: Never in any email.
GRADE_AND_BIRTHDATE_VALUES = ("1.75", "2004-03-21")
#: Raw and peso-formatted forms of the amount and balance.
AMOUNT_VALUES = ("98765.43", "98,765.43")
MARK_PATTERN = re.compile(r"\b[1-5]\.\d{2}\b")

#: The only notification types and student emails allowed to show money.
AMOUNT_ALLOWED_NOTIFICATIONS = frozenset({PAYMENT_SETTLED_EVENT, ACCOUNT_OVERDUE_EVENT})
AMOUNT_ALLOWED_EMAILS = frozenset({PAYMENT_RECEIPT_EMAIL, PAYMENT_OVERDUE_EMAIL})


def _assert_clean(name: str, title: str, body: str, *, amounts_allowed: bool) -> None:
    for value in GRADE_AND_BIRTHDATE_VALUES:
        assert value not in body, f"{name} body leaks {value}"
        assert value not in title, f"{name} title leaks {value}"
    if amounts_allowed:
        return
    for value in AMOUNT_VALUES:
        assert value not in body, f"{name} body leaks {value}"
        assert value not in title, f"{name} title leaks {value}"


@pytest.mark.parametrize("event_name", sorted(MESSAGES_BY_EVENT))
def test_rendered_body_has_no_grade_birthdate_or_unapproved_amount(
    event_name: str,
) -> None:
    rendered = render(Event(event_name, dict(SENSITIVE_PAYLOAD)))

    _assert_clean(
        event_name,
        rendered.title,
        rendered.body,
        amounts_allowed=event_name in AMOUNT_ALLOWED_NOTIFICATIONS,
    )


@pytest.mark.parametrize("template", sorted(student_emails.TEMPLATES))
def test_student_email_has_no_grade_birthdate_or_unapproved_amount(
    template: str,
) -> None:
    subject, body = student_emails.TEMPLATES[template].render(dict(SENSITIVE_PAYLOAD))

    _assert_clean(
        template, subject, body, amounts_allowed=template in AMOUNT_ALLOWED_EMAILS
    )


def test_payment_receipt_body_includes_amount_reference_and_new_balance() -> None:
    _, body = student_emails.TEMPLATES[PAYMENT_RECEIPT_EMAIL].render(
        {
            **SENSITIVE_PAYLOAD,
            "amount": "1500.00",
            "reference": "XND-REF-0001",
            "new_balance": "3500.00",
        }
    )

    assert "PHP 1,500.00" in body
    assert "XND-REF-0001" in body
    assert "PHP 3,500.00" in body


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
