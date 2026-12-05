"""The four student event emails, each sent exactly once (US-ADM-004).

Two steps, both driven by the outbox worker:

1. **Queue.** A handler subscribed to the source event stages one
   ``email.<template>`` message with :func:`publish_once`, keyed
   ``<template>:<id>:<student>``. The unique key turns a duplicate source event
   (a re-finalized section, a redelivered message) into a no-op.
2. **Deliver.** The handler for ``email.<template>`` locks its message, checks
   the receipt, applies the preference rule, sends, and writes the receipt only
   after the provider accepted the email. A failed send raises, so the outbox
   retries with backoff and the receipt never claims an email that did not go.

``billing.payment_settled`` is not published yet. The payment receipt is wired
to it so that #85 only has to publish the event, with the payload documented on
:data:`TEMPLATES`, from the transaction that settles the payment.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.emails import send_email
from cbpupsis_core.events import Event
from cbpupsis_core.exceptions import NotFoundError
from cbpupsis_database.session import AsyncSessionLocal
from cbpupsis_shared.domains.notifications import service
from cbpupsis_shared.domains.notifications.constants import (
    ACCOUNT_OVERDUE_EVENT,
    EMAIL_EVENT_PREFIX,
    ENROLLMENT_CONFIRMED_EMAIL,
    GRADES_FINALIZED_EVENT,
    GRADES_POSTED_EMAIL,
    OFFICIALLY_ENROLLED_EVENT,
    PAYMENT_OVERDUE_EMAIL,
    PAYMENT_RECEIPT_EMAIL,
    PAYMENT_SETTLED_EVENT,
    Channel,
)
from cbpupsis_shared.domains.users import client as users_client
from cbpupsis_shared.outbox import (
    add_receipt,
    already_delivered,
    lock_message,
    publish_once,
)

logger = logging.getLogger(__name__)

Payload = Mapping[str, object]


def _peso(value: object) -> str:
    return f"PHP {Decimal(str(value)):,.2f}"


def _long_date(value: object) -> str:
    day = date.fromisoformat(str(value))
    return f"{day:%B} {day.day}, {day.year}"


def _grades_posted(payload: Payload) -> tuple[str, str]:
    # Never the mark itself: an email can be forwarded, read over a shoulder,
    # or land in a shared inbox. The portal is behind sign-in.
    course = f"{payload['course_code']} ({payload['section_name']})"
    return (
        f"Grades posted for {payload['course_code']}",
        f"Your final grade for {course} has been posted. "
        "Sign in to the student portal to view it.",
    )


def _enrollment_confirmed(payload: Payload) -> tuple[str, str]:
    return (
        "Your enrollment is confirmed",
        "You are now officially enrolled for the term. Your Certificate of "
        "Registration is available in the student portal.",
    )


def _payment_receipt(payload: Payload) -> tuple[str, str]:
    return (
        "Payment received",
        f"We received your payment of {_peso(payload['amount'])}.\n"
        f"Reference: {payload['reference']}\n"
        f"New balance: {_peso(payload['new_balance'])}",
    )


def _payment_overdue(payload: Payload) -> tuple[str, str]:
    return (
        "Your student account is overdue",
        f"Your balance of {_peso(payload['amount'])} was due on "
        f"{_long_date(payload['due_date'])}. Sign in to the student portal to "
        "review your account and pay.",
    )


@dataclass(frozen=True)
class StudentEmailTemplate:
    """One student email: what triggers it and how it is keyed and worded."""

    name: str
    #: The domain event that queues this email.
    source_event: str
    #: Builds the ``<id>`` part of the dedupe key from the source payload.
    key_id: Callable[[Payload], str]
    render: Callable[[Payload], tuple[str, str]]
    #: Notification type whose email preference this follows. ``None`` means
    #: the email is always sent.
    preference_type: str | None = None

    @property
    def email_event(self) -> str:
        return f"{EMAIL_EVENT_PREFIX}{self.name}"


#: Source payloads (all ids as strings; ``user_id`` is the student):
#:
#: - ``grading.grades_finalized``: section_id, course_code, section_name.
#: - ``enrollment.officially_enrolled``: enrollment_id, term_id.
#: - ``billing.payment_settled`` (to be published by #85): payment_id,
#:   amount, reference, new_balance; amounts as decimal strings.
#: - ``billing.account_overdue``: billing_account_id, amount, due_date (ISO).
TEMPLATES: dict[str, StudentEmailTemplate] = {
    t.name: t
    for t in (
        StudentEmailTemplate(
            name=GRADES_POSTED_EMAIL,
            source_event=GRADES_FINALIZED_EVENT,
            key_id=lambda p: str(p["section_id"]),
            render=_grades_posted,
            preference_type=GRADES_FINALIZED_EVENT,
        ),
        StudentEmailTemplate(
            name=ENROLLMENT_CONFIRMED_EMAIL,
            source_event=OFFICIALLY_ENROLLED_EVENT,
            key_id=lambda p: str(p["enrollment_id"]),
            render=_enrollment_confirmed,
        ),
        StudentEmailTemplate(
            name=PAYMENT_RECEIPT_EMAIL,
            source_event=PAYMENT_SETTLED_EVENT,
            key_id=lambda p: str(p["payment_id"]),
            render=_payment_receipt,
        ),
        StudentEmailTemplate(
            name=PAYMENT_OVERDUE_EMAIL,
            source_event=ACCOUNT_OVERDUE_EVENT,
            # Once per due date: a new due date is a new notice.
            key_id=lambda p: f"{p['billing_account_id']}@{p['due_date']}",
            render=_payment_overdue,
            preference_type=ACCOUNT_OVERDUE_EVENT,
        ),
    )
}

_BY_SOURCE = {t.source_event: t for t in TEMPLATES.values()}
_BY_EMAIL_EVENT = {t.email_event: t for t in TEMPLATES.values()}

SOURCE_EVENTS: tuple[str, ...] = tuple(_BY_SOURCE)
EMAIL_EVENTS: tuple[str, ...] = tuple(_BY_EMAIL_EVENT)


def dedupe_key(template: StudentEmailTemplate, payload: Payload) -> str:
    """Return ``<template>:<id>:<student>``, the one-message-per-email key."""
    return f"{template.name}:{template.key_id(payload)}:{payload['user_id']}"


class StudentEmailDeliveryError(RuntimeError):
    """The provider refused the email; the outbox retries the message.

    Names the template, never the address: the text lands in
    ``outbox_messages.last_error``.
    """

    def __init__(self, template: str) -> None:
        super().__init__(f"Student email {template!r} was not accepted")


async def queue_email(event: Event, *, message_id: uuid.UUID) -> None:
    """Worker handler for a source event. Opens its own session."""
    async with AsyncSessionLocal() as db:
        await queue_email_on(db, event, message_id=message_id)


async def queue_email_on(
    db: AsyncSession, event: Event, *, message_id: uuid.UUID | None = None
) -> bool:
    """Stage this event's email unless it was already staged. Commits.

    A payload missing a field the template needs is an emitter bug that no
    retry fixes, so it is logged and skipped rather than raised.
    """
    template = _BY_SOURCE[event.name]
    try:
        key = dedupe_key(template, event.payload)
        template.render(event.payload)
    except (KeyError, ValueError, ArithmeticError):
        logger.error(
            "Student email payload incomplete; not queued",
            extra={"template": template.name, "source_message_id": str(message_id)},
        )
        return False
    staged = await publish_once(
        db,
        Event(name=template.email_event, payload=dict(event.payload)),
        key=key,
    )
    await db.commit()
    return staged


async def deliver_email(event: Event, *, message_id: uuid.UUID) -> None:
    """Worker handler for ``email.<template>``. Opens its own session."""
    async with AsyncSessionLocal() as db:
        await deliver_email_on(db, event, message_id=message_id)


async def deliver_email_on(
    db: AsyncSession, event: Event, *, message_id: uuid.UUID
) -> bool:
    """Send one queued student email at most once. Returns whether it was sent.

    Lock, check the receipt, send, then commit the receipt: the order
    ``auth/delivery.py`` uses. A receipt written before the send would turn a
    provider failure into a lost email, because the retry would find it.
    """
    template = _BY_EMAIL_EVENT[event.name]
    await lock_message(db, message_id)
    if await already_delivered(db, message_id, Channel.EMAIL):
        await db.commit()
        return False

    user_id = uuid.UUID(str(event.payload["user_id"]))
    if template.preference_type is not None:
        channels = await service.resolve_channels(db, user_id, template.preference_type)
        if Channel.EMAIL not in channels:
            await db.commit()
            return False

    try:
        user = await users_client.get_user(db, user_id)
    except NotFoundError:  # a deleted account has no address to retry for
        await db.commit()
        return False
    if not user.email:
        await db.commit()
        return False

    subject, body = template.render(event.payload)
    if not await send_email(to=user.email, subject=subject, body=body):
        # No receipt was staged, so the worker's failure commit records only
        # the attempt and the retry sends again.
        raise StudentEmailDeliveryError(template.name)
    add_receipt(db, message_id, Channel.EMAIL)
    await db.commit()
    return True
