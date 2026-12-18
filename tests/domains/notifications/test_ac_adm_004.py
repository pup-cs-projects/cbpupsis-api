"""US-ADM-004: the four student event emails, each sent exactly once (#196).

Driven through the real outbox: a source event is staged, ``drain_outbox`` runs
the worker until it settles, and ``sent_emails`` captures what the provider
would have received.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.events import Event
from cbpupsis_database.models.billing import Payment, StudentBillingAccount
from cbpupsis_database.models.notifications import Notification
from cbpupsis_database.models.outbox import OutboxMessage
from cbpupsis_shared.domains.billing import service as billing_service
from cbpupsis_shared.domains.billing.client import sweep_overdue_accounts
from cbpupsis_shared.domains.notifications import service as notifications_service
from cbpupsis_shared.domains.notifications import student_emails
from cbpupsis_shared.domains.notifications.constants import Channel
from cbpupsis_shared.domains.notifications.exceptions import (
    MandatoryNotificationError,
)
from cbpupsis_shared.outbox import OutboxStatus, publish_transactional

SECTION_ID = "6f1d2c3b-0000-4000-8000-000000000001"
ENROLLMENT_ID = "6f1d2c3b-0000-4000-8000-000000000002"
TERM_ID = "6f1d2c3b-0000-4000-8000-000000000003"
PAYMENT_ID = "6f1d2c3b-0000-4000-8000-000000000004"
ACCOUNT_ID = "6f1d2c3b-0000-4000-8000-000000000005"

SUBJECTS = {
    "grades_posted": "[CBPUPSIS] Official Grade Posted for CS101",
    "enrollment_confirmed": (
        "[CBPUPSIS] Enrollment Confirmed: Download Your Official CoR"
    ),
    "payment_receipt": "[CBPUPSIS] Payment Received",
    "payment_overdue": "[CBPUPSIS] Your Student Account Is Overdue",
}


def _source_payload(template: str, user_id: str) -> dict[str, str]:
    return {
        "grades_posted": {
            "user_id": user_id,
            "section_id": SECTION_ID,
            "enrollment_id": ENROLLMENT_ID,
            "course_code": "CS101",
            "section_name": "BSCS 1-1",
            "finalized_at": "2026-12-01T09:00:00+08:00",
        },
        "enrollment_confirmed": {
            "user_id": user_id,
            "enrollment_id": ENROLLMENT_ID,
            "term_id": TERM_ID,
        },
        "payment_receipt": {
            "user_id": user_id,
            "payment_id": PAYMENT_ID,
            "amount": "1500.00",
            "reference": "OR-2026-000123",
            "new_balance": "2250.50",
        },
        "payment_overdue": {
            "user_id": user_id,
            "billing_account_id": ACCOUNT_ID,
            "term_id": TERM_ID,
            "amount": "3750.50",
            "due_date": "2026-12-01",
            "penalty_amount": "100.00",
            "rule": "fixed",
        },
    }[template]


def _source_event(template: str, user_id: str, **extra: str) -> Event:
    return Event(
        name=student_emails.TEMPLATES[template].source_event,
        payload={**_source_payload(template, user_id), **extra},
    )


def _mail(sent: list[dict[str, str]], template: str) -> list[dict[str, str]]:
    return [m for m in sent if m["subject"] == SUBJECTS[template]]


async def _email_messages(db: AsyncSession, template: str) -> list[OutboxMessage]:
    return list(
        await db.scalars(
            select(OutboxMessage).where(OutboxMessage.event_name == f"email.{template}")
        )
    )


@pytest.mark.parametrize("template", sorted(SUBJECTS))
def test_ac_adm_004_each_template_renders_with_sample_data(template: str) -> None:
    subject, body = student_emails.TEMPLATES[template].render(
        _source_payload(template, str(uuid.uuid4()))
    )
    assert subject == SUBJECTS[template]
    assert body.strip()


def test_ac_adm_004_1_grades_posted_never_contains_the_mark() -> None:
    payload = _source_payload("grades_posted", str(uuid.uuid4()))
    payload |= {"mark": "1.25", "final_grade": "1.25", "remarks": "PASSED"}

    subject, body = student_emails.TEMPLATES["grades_posted"].render(payload)

    for leaked in ("1.25", "PASSED"):
        assert leaked not in subject
        assert leaked not in body
    assert "CS101" in body


def test_ac_adm_004_3_payment_receipt_holds_amount_reference_and_new_balance() -> None:
    _, body = student_emails.TEMPLATES["payment_receipt"].render(
        _source_payload("payment_receipt", str(uuid.uuid4()))
    )

    assert "PHP 1,500.00" in body
    assert "OR-2026-000123" in body
    assert "PHP 2,250.50" in body


@pytest.mark.parametrize("template", sorted(SUBJECTS))
async def test_ac_adm_004_5_firing_an_event_twice_sends_one_email(
    template: str,
    db: AsyncSession,
    registered_user: dict[str, str],
    drain_outbox,
    sent_emails: list[dict[str, str]],
) -> None:
    for _ in range(2):
        publish_transactional(db, _source_event(template, registered_user["id"]))
        await db.commit()
        await drain_outbox()

    messages = await _email_messages(db, template)
    assert len(messages) == 1
    template_id = student_emails.TEMPLATES[template].key_id(
        _source_payload(template, registered_user["id"])
    )
    assert messages[0].dedupe_key == (
        f"{template}:{template_id}:{registered_user['id']}"
    )
    delivered = _mail(sent_emails, template)
    assert len(delivered) == 1
    assert delivered[0]["to"] == registered_user["email"]


async def test_ac_adm_004_3_settled_payment_queues_one_receipt_with_new_balance(
    db: AsyncSession,
    registered_user: dict[str, str],
    drain_outbox,
    sent_emails: list[dict[str, str]],
) -> None:
    """Settling a payment publishes billing.payment_settled; a replay sends nothing."""
    student_id = uuid.UUID(registered_user["id"])
    account = StudentBillingAccount(
        student_id=student_id,
        academic_term_id=uuid.uuid4(),
        gross_amount=Decimal("5000.00"),
        due_date=date(2026, 12, 1),
    )
    db.add(account)
    await db.flush()
    payment = Payment(
        billing_account_id=account.id,
        student_id=student_id,
        idempotency_key="adm-004-receipt",
        merchant_reference=f"m-{uuid.uuid4().hex[:20]}",
        amount=Decimal("1500.00"),
    )
    db.add(payment)
    await db.commit()

    for _ in range(2):
        await billing_service.settle_payment(
            db,
            payment_id=payment.id,
            gateway_reference="XND-REF-0001",
            source="xendit_webhook",
        )
        await drain_outbox()

    messages = await _email_messages(db, "payment_receipt")
    assert [m.dedupe_key for m in messages] == [
        f"payment_receipt:{payment.id}:{student_id}"
    ]
    delivered = _mail(sent_emails, "payment_receipt")
    assert len(delivered) == 1
    assert delivered[0]["to"] == registered_user["email"]
    assert "PHP 1,500.00" in delivered[0]["body"]
    assert "XND-REF-0001" in delivered[0]["body"]
    assert "PHP 3,500.00" in delivered[0]["body"]


async def test_ac_adm_004_4_overdue_job_queues_once_per_due_date(
    db: AsyncSession,
    registered_user: dict[str, str],
    drain_outbox,
    sent_emails: list[dict[str, str]],
) -> None:
    account = StudentBillingAccount(
        student_id=uuid.UUID(registered_user["id"]),
        academic_term_id=uuid.uuid4(),
        gross_amount=Decimal("5000.00"),
        due_date=date(2026, 12, 1),
    )
    db.add(account)
    await db.commit()
    after_due = datetime(2026, 12, 3, 1, 0, tzinfo=UTC)

    assert await sweep_overdue_accounts(db, as_of=after_due) == 1
    assert await sweep_overdue_accounts(db, as_of=after_due + timedelta(days=1)) == 0
    await drain_outbox()
    # A replayed overdue event for the same due date queues nothing new.
    publish_transactional(
        db,
        Event(
            name="billing.account_overdue",
            payload={
                "user_id": registered_user["id"],
                "billing_account_id": str(account.id),
                "amount": "5100.00",
                "due_date": "2026-12-01",
            },
        ),
    )
    await db.commit()
    await drain_outbox()

    messages = await _email_messages(db, "payment_overdue")
    assert [m.dedupe_key for m in messages] == [
        f"payment_overdue:{account.id}@2026-12-01:{registered_user['id']}"
    ]
    delivered = _mail(sent_emails, "payment_overdue")
    assert len(delivered) == 1
    assert "PHP 5,100.00" in delivered[0]["body"]
    assert "December 1, 2026" in delivered[0]["body"]


async def test_ac_adm_004_4_overdue_job_skips_accounts_not_yet_due_or_settled(
    db: AsyncSession, registered_user: dict[str, str]
) -> None:
    student = uuid.UUID(registered_user["id"])
    db.add_all(
        [
            StudentBillingAccount(
                student_id=student,
                academic_term_id=uuid.uuid4(),
                gross_amount=Decimal("5000.00"),
                due_date=date(2026, 12, 10),
            ),
            StudentBillingAccount(
                student_id=student,
                academic_term_id=uuid.uuid4(),
                gross_amount=Decimal("5000.00"),
                amount_paid=Decimal("5000.00"),
                due_date=date(2026, 12, 1),
            ),
        ]
    )
    await db.commit()

    notified = await sweep_overdue_accounts(
        db, as_of=datetime(2026, 12, 3, 1, 0, tzinfo=UTC)
    )

    assert notified == 0


async def test_ac_adm_004_6_three_provider_failures_then_success_deliver_once(
    db: AsyncSession,
    registered_user: dict[str, str],
    drain_outbox,
    sent_emails: list[dict[str, str]],
    monkeypatch,
) -> None:
    outcomes = iter([False, False, False, True])
    attempts: list[str] = []

    async def _flaky(*, to: str, subject: str, body: str) -> bool:
        attempts.append(subject)
        accepted = next(outcomes)
        if accepted:
            sent_emails.append({"to": to, "subject": subject, "body": body})
        return accepted

    monkeypatch.setattr(student_emails, "send_email", _flaky)
    publish_transactional(db, _source_event("payment_receipt", registered_user["id"]))
    await db.commit()

    await drain_outbox()
    for _ in range(4):
        # Skip the backoff wait rather than sleeping through it.
        await db.execute(
            update(OutboxMessage)
            .where(OutboxMessage.status == OutboxStatus.PENDING)
            .values(available_at=datetime.now(UTC) - timedelta(seconds=1))
        )
        await db.commit()
        await drain_outbox()

    (message,) = await _email_messages(db, "payment_receipt")
    assert attempts == [SUBJECTS["payment_receipt"]] * 4
    assert message.status == OutboxStatus.DISPATCHED
    assert message.attempts == 4
    assert len(_mail(sent_emails, "payment_receipt")) == 1


async def test_ac_adm_004_7_grades_email_follows_preference_in_app_does_not(
    db: AsyncSession,
    registered_user: dict[str, str],
    drain_outbox,
    sent_emails: list[dict[str, str]],
) -> None:
    user_id = uuid.UUID(registered_user["id"])
    await notifications_service.set_preference(
        db, user_id, "grading.grades_finalized", Channel.EMAIL, False
    )
    with pytest.raises(MandatoryNotificationError):
        await notifications_service.set_preference(
            db, user_id, "grading.grades_finalized", Channel.IN_APP, False
        )

    publish_transactional(db, _source_event("grades_posted", registered_user["id"]))
    await db.commit()
    await drain_outbox()

    assert _mail(sent_emails, "grades_posted") == []
    in_app = list(
        await db.scalars(
            select(Notification).where(
                Notification.user_id == user_id,
                Notification.notification_type == "grading.grades_finalized",
            )
        )
    )
    assert len(in_app) == 1


async def test_ac_adm_004_7_grades_email_is_sent_once_by_default(
    db: AsyncSession,
    registered_user: dict[str, str],
    drain_outbox,
    sent_emails: list[dict[str, str]],
) -> None:
    publish_transactional(db, _source_event("grades_posted", registered_user["id"]))
    await db.commit()
    await drain_outbox()

    # One email in total: the generic notification pipeline no longer sends
    # its own copy for this type.
    assert len(sent_emails_for(sent_emails, registered_user["email"])) == 1
    assert len(_mail(sent_emails, "grades_posted")) == 1


async def test_ac_adm_004_7_overdue_notice_cannot_be_switched_off(
    db: AsyncSession,
    registered_user: dict[str, str],
    drain_outbox,
    sent_emails: list[dict[str, str]],
) -> None:
    user_id = uuid.UUID(registered_user["id"])
    for channel in (Channel.EMAIL, Channel.IN_APP):
        with pytest.raises(MandatoryNotificationError):
            await notifications_service.set_preference(
                db, user_id, "billing.account_overdue", channel, False
            )

    publish_transactional(db, _source_event("payment_overdue", registered_user["id"]))
    await db.commit()
    await drain_outbox()

    assert len(_mail(sent_emails, "payment_overdue")) == 1


async def test_ac_adm_004_7_preference_screen_matches_the_rules(
    db: AsyncSession, registered_user: dict[str, str]
) -> None:
    preferences = {
        (p.notification_type, p.channel): p.editable
        for p in await notifications_service.get_preferences(
            db, uuid.UUID(registered_user["id"])
        )
    }

    assert preferences[("grading.grades_finalized", Channel.EMAIL)] is True
    assert preferences[("grading.grades_finalized", Channel.IN_APP)] is False
    assert preferences[("billing.account_overdue", Channel.EMAIL)] is False
    assert preferences[("billing.account_overdue", Channel.IN_APP)] is False


@pytest.mark.parametrize("template", ["enrollment_confirmed", "payment_receipt"])
def test_ac_adm_004_7_transactional_emails_have_no_opt_out(template: str) -> None:
    assert student_emails.TEMPLATES[template].preference_type is None


def sent_emails_for(sent: list[dict[str, str]], address: str) -> list[dict[str, str]]:
    return [m for m in sent if m["to"] == address and "token=" not in m["body"]]
