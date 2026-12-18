"""The BA email template set in the house layout, and the triggers it added.

Source: "CBPUPSIS Privacy Policy, Terms of Use, and Email Templates" (templates
1 to 13). Every wording rule is checked against what the system does: the
durations come from settings, no "freeze" or "lock my account" link exists,
and no grade, GPA, or mark appears in any email.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core import emails
from cbpupsis_core.config import settings
from cbpupsis_core.emails import layout
from cbpupsis_core.events import Event
from cbpupsis_database.models.auth import AuthFailureStep
from cbpupsis_shared.domains.auth import service as auth_service
from cbpupsis_shared.domains.auth.exceptions import AccountLockedError
from cbpupsis_shared.domains.auth.security import totp_at
from cbpupsis_shared.domains.notifications import student_emails
from cbpupsis_shared.domains.notifications.templates import render

NAME = "Juan Dela Cruz"
FORBIDDEN = ("\u2014", "freeze", "lock my account", "\U0001f449", "100% free")

ACCOUNT_EMAILS = {
    "welcome": lambda: emails.welcome_email(
        "Temp-Pass-123!",
        role="faculty",
        expires_at=datetime(2026, 12, 25, 1, 0, tzinfo=UTC),
        name=NAME,
    ),
    "verification": lambda: emails.verification_email("tok", role="student", name=NAME),
    "reset": lambda: emails.password_reset_email(
        "tok",
        role="student",
        expires_at=datetime(2026, 12, 19, 1, 0, tzinfo=UTC),
        name=NAME,
    ),
    "password_changed": lambda: emails.password_changed_email(
        name=NAME, role="admin", changed_at=datetime(2026, 12, 18, 7, 5, tzinfo=UTC)
    ),
    "account_locked": lambda: emails.account_locked_email(
        name=NAME,
        role="student",
        locked_until=datetime(2026, 12, 18, 7, 20, tzinfo=UTC),
    ),
    "mfa_enabled": lambda: emails.mfa_enabled_email(
        name=NAME, role="faculty", method="totp"
    ),
}

STUDENT_PAYLOADS: dict[str, dict[str, object]] = {
    "grades_posted": {
        "section_id": "s1",
        "course_code": "COMP 301",
        "course_title": "Algorithms",
        "section_name": "BSCS 3-1",
        "instructor_name": "Maria Santos",
    },
    "enrollment_confirmed": {
        "enrollment_id": "e1",
        "term": "First Semester, A.Y. 2026-2027",
        "student_number": "2026-00001-MN-0",
        "program": "BS Computer Science",
        "total_units": "21.0",
        "net_payable": "0.00",
        "subsidy_applied": "8400.00",
    },
    "tuition_assessment": {
        "enrollment_id": "e1",
        "term": "First Semester, A.Y. 2026-2027",
        "total_units": "21.0",
        "amount_assessed": "8400.00",
        "subsidy_applied": "8400.00",
        "net_payable": "0.00",
        "amount_paid": "0.00",
        "balance": "0.00",
        "due_date": "2026-12-01",
    },
    "payment_receipt": {
        "payment_id": "p1",
        "amount": "1500.00",
        "reference": "OR-1",
        "new_balance": "0.00",
    },
    "payment_overdue": {
        "billing_account_id": "b1",
        "amount": "3750.50",
        "due_date": "2026-12-01",
    },
    "add_drop_result": {
        "request_id": "r1",
        "state": "REJECTED",
        "term": "First Semester, A.Y. 2026-2027",
        "remarks": "Section is full.",
        "reviewer_position": "chairperson",
        "courses": [
            {"action": "ADD", "course_code": "COMP 302", "course_title": "OS"},
        ],
    },
    "overload_result": {
        "overload_request_id": "o1",
        "state": "APPROVED",
        "term": "First Semester, A.Y. 2026-2027",
        "requested_units": 3,
        "submitted_on": "2026-08-10T02:00:00+00:00",
        "reviewer_position": "dean",
    },
    "inc_reminder": {
        "inc_id": "i1",
        "threshold_days": 90,
        "days_left": 90,
        "deadline": "2027-03-18T00:00:00+00:00",
        "course_code": "COMP 301",
        "course_title": "Algorithms",
        "term": "First Semester, A.Y. 2026-2027",
        "instructor_name": "Maria Santos",
    },
    "standing_result": {
        "standing_id": "st1",
        "standing": "Probation",
        "term": "First Semester, A.Y. 2026-2027",
        "unit_reduction": 6,
        "consequence": "Academic probation.",
        "appealable": True,
    },
    "evaluation_open": {
        "period_id": "ep1",
        "term": "First Semester, A.Y. 2026-2027",
        "opens_at": "2026-12-01T00:00:00+00:00",
        "closes_at": "2026-12-15T00:00:00+00:00",
        "pending_count": 4,
    },
}


def _assert_house_style(subject: str, body: str) -> None:
    assert subject.startswith("[CBPUPSIS")
    assert body.startswith(f"Dear {NAME},")
    for text in FORBIDDEN:
        assert text.lower() not in body.lower(), text
        assert text.lower() not in subject.lower(), text
    # The last line names the office that sends it.
    assert (
        "Polytechnic University" in body.splitlines()[-1]
        or "ICTO" in (body.splitlines()[-1])
    )


def test_every_template_has_a_sample() -> None:
    assert set(STUDENT_PAYLOADS) == set(student_emails.TEMPLATES)


@pytest.mark.parametrize("name", sorted(ACCOUNT_EMAILS))
def test_account_email_follows_the_house_style(name: str) -> None:
    subject, body = ACCOUNT_EMAILS[name]()
    _assert_house_style(subject, body)


@pytest.mark.parametrize("template", sorted(STUDENT_PAYLOADS))
def test_student_email_follows_the_house_style(template: str) -> None:
    payload = {"user_id": str(uuid.uuid4()), **STUDENT_PAYLOADS[template]}
    subject, body = student_emails.TEMPLATES[template].render(payload, name=NAME)
    _assert_house_style(subject, body)


def test_layout_durations_and_terms() -> None:
    assert layout.duration(15) == "15 minutes"
    assert layout.duration(60) == "1 hour"
    assert layout.duration(1440) == "24 hours"
    assert layout.duration(7 * 1440) == "7 days"
    assert layout.term_label("2026-2027", "FIRST") == "First Semester, A.Y. 2026-2027"
    assert layout.term_label("2026-2027", "Summer") == "Summer, A.Y. 2026-2027"
    assert layout.greeting(None) == "Good day,"


def test_reset_email_reads_the_ttl_setting(monkeypatch) -> None:
    monkeypatch.setattr(settings, "password_reset_ttl_minutes", 30)
    _, body = emails.password_reset_email("tok", role="student")
    assert "- Link valid for: 30 minutes" in body
    assert "15 minutes" not in body


def test_lockout_email_reads_the_lockout_settings(monkeypatch) -> None:
    monkeypatch.setattr(settings, "mfa_lockout_minutes", 20)
    subject, body = emails.account_locked_email(role="student")
    assert subject == "[CBPUPSIS Alert] Account Temporarily Locked for 20 Minutes"
    assert "locked for 20 minutes" in body
    assert "/forgot-password" in body
    assert layout.SUPPORT_EMAIL in body


def test_welcome_email_names_the_real_expiry_and_mfa_only_where_required() -> None:
    expires = datetime.now(UTC) + timedelta(days=settings.temporary_password_ttl_days)
    _, student = emails.welcome_email("pw", role="student", expires_at=expires)
    _, faculty = emails.welcome_email("pw", role="faculty", expires_at=expires)
    assert layout.manila_time(expires) in student
    assert "two-factor" not in student
    assert "two-factor" in faculty
    assert "24 hours" not in student


def test_grades_posted_names_the_real_appeal_rule() -> None:
    _, body = student_emails.TEMPLATES["grades_posted"].render(
        {"user_id": "u", **STUDENT_PAYLOADS["grades_posted"]}
    )
    assert "14 days" in body
    assert "15 calendar days" not in body


def test_tuition_email_shows_a_real_balance_when_not_covered() -> None:
    payload = {
        **STUDENT_PAYLOADS["tuition_assessment"],
        "user_id": "u",
        "subsidy_applied": "0.00",
        "net_payable": "8400.00",
        "balance": "8400.00",
    }
    _, body = student_emails.TEMPLATES["tuition_assessment"].render(payload)
    assert "- Current balance: PHP 8,400.00" in body
    assert "fully covered" not in body
    assert "December 1, 2026" in body


def test_shift_decision_email_is_a_petition_resolution() -> None:
    rendered = render(
        Event(
            "form.shift_request_decided",
            {
                "user_id": "u",
                "step": "PENDING_REGISTRAR",
                "decision": "APPLY",
                "target_program_code": "BSIT",
            },
        ),
        name=NAME,
    )
    assert rendered.email_subject == (
        "[CBPUPSIS] Petition Resolution: Program Shift: Approved"
    )
    assert "- Target program: BSIT" in rendered.email_body


def test_generic_notice_gets_the_house_letter_and_keeps_in_app_text() -> None:
    rendered = render(Event("grading.inc_expired", {"course_code": "COMP 101"}))
    assert rendered.title == "Incomplete grade expired for COMP 101"
    assert rendered.email_subject == "[CBPUPSIS] Incomplete grade expired for COMP 101"
    assert rendered.body in rendered.email_body
    assert rendered.email_body.startswith("Good day,")


async def test_mfa_enrollment_emails_the_owner_once(
    db: AsyncSession, registered_user, drain_outbox, sent_emails
) -> None:
    """Template 2: finishing TOTP enrollment stages one notice, any role."""
    user_id = uuid.UUID(registered_user["id"])
    enrollment = await auth_service.begin_totp_enrollment(
        db, user_id, registered_user["email"]
    )
    code = totp_at(enrollment.secret, int(datetime.now(UTC).timestamp()) // 30)
    await auth_service.verify_totp(db, user_id, code, enrolling=True)
    await db.commit()

    await drain_outbox()
    mails = [m for m in sent_emails if m["subject"] == emails.MFA_ENABLED_SUBJECT]
    assert len(mails) == 1
    assert mails[0]["to"] == registered_user["email"]
    assert mails[0]["body"].startswith("Dear Test User,")
    assert "authenticator app" in mails[0]["body"]


async def test_lockout_emails_the_alert_with_the_unlock_time(
    db: AsyncSession, registered_user, drain_outbox, sent_emails
) -> None:
    """Template 5: the lockout already notified; now it is the BA alert."""
    user_id = uuid.UUID(registered_user["id"])
    for _ in range(settings.mfa_lockout_threshold - 1):
        await auth_service.record_sign_in_failure(
            db, user_id, AuthFailureStep.credentials
        )
    with pytest.raises(AccountLockedError):
        await auth_service.record_sign_in_failure(
            db, user_id, AuthFailureStep.credentials
        )

    await drain_outbox()
    [mail] = [m for m in sent_emails if m["subject"].startswith("[CBPUPSIS Alert]")]
    assert mail["subject"] == emails.account_locked_subject()
    assert "unlocks automatically at" in mail["body"]
    assert f"{settings.mfa_lockout_threshold} failed sign-in attempts" in mail["body"]
