"""The student event emails, each sent exactly once (US-ADM-004).

Two steps, both driven by the outbox worker:

1. **Queue.** A handler subscribed to the source event stages one
   ``email.<template>`` message per template with :func:`publish_once`, keyed
   ``<template>:<id>:<student>``. The unique key turns a duplicate source event
   (a re-finalized section, a redelivered message, a daily job seeing the same
   reminder twice) into a no-op.
2. **Deliver.** The handler for ``email.<template>`` locks its message, checks
   the receipt, applies the preference rule, sends, and writes the receipt only
   after the provider accepted the email. A failed send raises, so the outbox
   retries with backoff and the receipt never claims an email that did not go.

The wording follows the BA template set ("CBPUPSIS Privacy Policy, Terms of
Use, and Email Templates", templates 6 to 13) in the house layout of
:mod:`cbpupsis_core.emails.layout`, with every fact taken from the system:
no grade, GPA, or mark in any email (RA 10173, BR-AUTH-007); amounts only in
the billing emails, and only the student's own; durations and limits from the
settings and constants that enforce them.

Every field a template reads beyond the dedupe id is optional, so a message
staged before a field was added still renders.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.config import settings
from cbpupsis_core.emails import layout, send_email
from cbpupsis_core.events import Event
from cbpupsis_core.exceptions import NotFoundError
from cbpupsis_database.session import AsyncSessionLocal
from cbpupsis_shared.domains.grade_appeals.constants import ESCALATION_DAYS
from cbpupsis_shared.domains.notifications import service
from cbpupsis_shared.domains.notifications.constants import (
    ACCOUNT_OVERDUE_EVENT,
    ADD_DROP_DECIDED_EVENT,
    ADD_DROP_RESULT_EMAIL,
    EMAIL_EVENT_PREFIX,
    ENROLLMENT_CONFIRMED_EMAIL,
    EVALUATION_OPEN_EMAIL,
    EVALUATION_PERIOD_OPEN_EVENT,
    GRADES_FINALIZED_EVENT,
    GRADES_POSTED_EMAIL,
    INC_DEADLINE_REMINDER_EVENT,
    INC_REMINDER_EMAIL,
    OFFICIALLY_ENROLLED_EVENT,
    OVERLOAD_DECIDED_EVENT,
    OVERLOAD_RESULT_EMAIL,
    PAYMENT_OVERDUE_EMAIL,
    PAYMENT_RECEIPT_EMAIL,
    PAYMENT_SETTLED_EVENT,
    STANDING_EVALUATED_EVENT,
    STANDING_RESULT_EMAIL,
    TUITION_ASSESSMENT_EMAIL,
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
Renderer = Callable[..., tuple[str, str]]

#: How a reviewer's position reads in "Reviewed by".
POSITION_TITLES = {
    "dean": "College Dean",
    "chairperson": "Department Chairperson",
    "registrar": "University Registrar",
}


def _peso(value: object) -> str:
    return f"PHP {Decimal(str(value)):,.2f}"


def _long_date(value: object) -> str:
    text = str(value)
    if "T" in text:
        return layout.long_date(datetime.fromisoformat(text))
    day = date.fromisoformat(text)
    return f"{day:%B} {day.day}, {day.year}"


def _portal(path: str) -> str:
    return f"{settings.frontend_url_for('student').rstrip('/')}{path}"


def _term(payload: Payload) -> str:
    label = payload.get("term")
    if label:
        return str(label)
    return layout.term_label(payload.get("academic_year"), payload.get("semester"))


def _course(payload: Payload) -> str | None:
    code, title = payload.get("course_code"), payload.get("course_title")
    if code and title:
        return f"{code} - {title}"
    return str(code) if code else None


def _verdict(payload: Payload) -> str:
    return (
        "Approved"
        if str(payload.get("state", "")).upper() == "APPROVED"
        else ("Rejected")
    )


def _remarks(payload: Payload) -> str | None:
    remarks = payload.get("remarks")
    return f'"{remarks}"' if remarks else None


def _grades_posted(payload: Payload, name: str | None = None) -> tuple[str, str]:
    # Never the mark itself: an email can be forwarded, read over a shoulder,
    # or land in a shared inbox. The portal is behind sign-in.
    course_code = payload["course_code"]
    body = layout.compose(
        name,
        "Your instructor has finalized and posted the official final grade for:\n"
        + layout.details(
            [
                ("Course", _course(payload)),
                ("Section", payload["section_name"]),
                ("Instructor", payload.get("instructor_name")),
            ]
        ),
        "To protect your privacy under the Data Privacy Act of 2012 (RA 10173), "
        "grades are never shown in email. Sign in to the student portal to view "
        "your grade.",
        layout.link("View my grades on the secure portal", _portal("/grades")),
        "Grade appeal: if you believe your grade has an error, you can file a "
        "grade appeal from the student portal. Your instructor reviews it first; "
        f"an appeal with no decision after {ESCALATION_DAYS} days goes to the "
        "Department Chairperson.",
        layout.link("File a grade appeal", _portal("/forms/grade-appeal")),
        sign_off=layout.REGISTRAR,
    )
    return layout.subject(f"Official Grade Posted for {course_code}"), body


def _tuition_status(payload: Payload) -> str | None:
    net, subsidy = payload.get("net_payable"), payload.get("subsidy_applied")
    if net is None or subsidy is None:
        return None
    if Decimal(str(net)) == 0 and Decimal(str(subsidy)) > 0:
        return "Covered by the Free Higher Education subsidy (RA 10931)"
    if Decimal(str(net)) == 0:
        return "No amount payable"
    return "Amount payable; see your Tuition Assessment email"


def _enrollment_confirmed(payload: Payload, name: str | None = None) -> tuple[str, str]:
    units = payload.get("total_units")
    body = layout.compose(
        name,
        f"Congratulations! Your registration for {_term(payload)} is officially "
        "confirmed.",
        "Your enrollment summary:\n"
        + layout.details(
            [
                ("Student No.", payload.get("student_number")),
                ("Program", payload.get("program")),
                ("Total units", f"{units} units" if units is not None else None),
                ("Tuition status", _tuition_status(payload)),
            ]
        ),
        "Your official Certificate of Registration (CoR) carries a verification "
        "link the University can check.",
        layout.link("Download my official CoR", _portal("/enrollment/certificate")),
        "Important: please check your schedule. If you need a correction, file an "
        "add/drop request from the portal while the add/drop period is open.",
        sign_off=layout.REGISTRAR,
    )
    return layout.subject("Enrollment Confirmed: Download Your Official CoR"), body


def _tuition_assessment(payload: Payload, name: str | None = None) -> tuple[str, str]:
    gross = Decimal(str(payload["amount_assessed"]))
    subsidy = Decimal(str(payload["subsidy_applied"]))
    net = Decimal(str(payload["net_payable"]))
    balance = Decimal(str(payload.get("balance", net)))
    units = payload.get("total_units")
    due = payload.get("due_date")
    if balance == 0 and net == 0 and subsidy > 0:
        status = (
            "Your assessed tuition and fees are fully covered by the Free Higher "
            "Education subsidy under the Universal Access to Quality Tertiary "
            "Education Act (RA 10931). You have no balance for this term."
        )
    elif balance == 0:
        status = "You have no balance for this term."
    else:
        when = f" on or before {_long_date(due)}" if due else ""
        status = (
            f"Please settle your balance of {_peso(balance)}{when} from the "
            "student portal."
        )
    body = layout.compose(
        name,
        f"Here is your billing assessment for {_term(payload)}.",
        "Billing breakdown:\n"
        + layout.details(
            [
                ("Total units enrolled", f"{units} units" if units else None),
                ("Assessed tuition and fees", _peso(gross)),
                ("RA 10931 Free Higher Education subsidy", f"-{_peso(subsidy)}"),
                ("Net amount payable", _peso(net)),
                (
                    "Amount paid",
                    _peso(payload["amount_paid"])
                    if payload.get("amount_paid") is not None
                    else None,
                ),
                ("Current balance", _peso(balance)),
                ("Payment due date", _long_date(due) if due else None),
            ]
        ),
        status,
        layout.link("View my billing statement and payments", _portal("/account")),
        sign_off=layout.ACCOUNTING,
    )
    return layout.subject("Tuition Assessment & Free Higher Education Ledger"), body


def _payment_receipt(payload: Payload, name: str | None = None) -> tuple[str, str]:
    body = layout.compose(
        name,
        "We received your payment. Thank you.",
        "Payment details:\n"
        + layout.details(
            [
                ("Amount paid", _peso(payload["amount"])),
                ("Reference", payload["reference"]),
                ("New balance", _peso(payload["new_balance"])),
            ]
        ),
        layout.link("View my billing statement and payments", _portal("/account")),
        sign_off=layout.ACCOUNTING,
    )
    return layout.subject("Payment Received"), body


def _payment_overdue(payload: Payload, name: str | None = None) -> tuple[str, str]:
    body = layout.compose(
        name,
        "Your student account has an overdue balance.",
        "Account details:\n"
        + layout.details(
            [
                ("Balance due", _peso(payload["amount"])),
                ("Due date", _long_date(payload["due_date"])),
            ]
        ),
        "Please sign in to the student portal to review your account and pay.",
        layout.link("Pay my balance", _portal("/account")),
        sign_off=layout.ACCOUNTING,
    )
    return layout.subject("Your Student Account Is Overdue"), body


def _add_drop_result(payload: Payload, name: str | None = None) -> tuple[str, str]:
    verdict = _verdict(payload)
    changes = [
        (
            str(item.get("action", "")).title() or "Change",
            _course(item),
        )
        for item in payload.get("courses") or ()  # type: ignore[union-attr]
        if isinstance(item, Mapping)
    ]
    approved = verdict == "Approved"
    next_steps = (
        "Your class schedule has been updated and your Certificate of "
        "Registration (CoR) has been reissued. Download your updated CoR from "
        "the portal.\n\n"
        + layout.link("Download my updated CoR", _portal("/enrollment/certificate"))
        if approved
        else "You remain enrolled in your previous schedule."
    )
    body = layout.compose(
        name,
        "Your Application for Change of Enrollment (add/drop request) for "
        f"{_term(payload)} has been reviewed.",
        "Request details:\n"
        + layout.details(
            [
                *changes,
                ("Status", verdict),
                (
                    "Reviewed by",
                    POSITION_TITLES.get(str(payload.get("reviewer_position"))),
                ),
                ("Official remarks", _remarks(payload)),
            ]
        ),
        "Next steps:\n" + next_steps,
        sign_off=layout.REGISTRAR,
    )
    return layout.subject(f"Add/Drop Request Update: {verdict}"), body


def _overload_result(payload: Payload, name: str | None = None) -> tuple[str, str]:
    verdict = _verdict(payload)
    units = payload.get("requested_units")
    submitted = payload.get("submitted_on")
    when = f" submitted on {_long_date(submitted)}" if submitted else ""
    if verdict == "Approved":
        extra = (
            f"the {units} approved overload units"
            if units
            else "your approved overload"
        )
        next_steps = (
            f"Your unit limit for {_term(payload)} now includes {extra}. You may "
            "now add your approved subjects in the portal.\n\n"
            + layout.link("Add my subjects", _portal("/enrollment/add-drop"))
        )
    else:
        next_steps = "Please follow your regular load for the term."
    body = layout.compose(
        name,
        f"Your Academic Petition for an overload{when} has been reviewed.",
        "Resolution details:\n"
        + layout.details(
            [
                ("Petition type", "Overload"),
                ("Requested additional units", units),
                ("Result", verdict),
                (
                    "Reviewed by",
                    POSITION_TITLES.get(
                        str(payload.get("reviewer_position") or "dean")
                    ),
                ),
                ("Official remarks", _remarks(payload)),
            ]
        ),
        "Next steps:\n" + next_steps,
        sign_off=layout.DEANS_OFFICE,
    )
    return layout.subject(f"Petition Resolution: Overload: {verdict}"), body


def _inc_reminder(payload: Payload, name: str | None = None) -> tuple[str, str]:
    days_left = int(str(payload["days_left"]))
    deadline = payload.get("deadline")
    deadline_text = (
        f"{_long_date(deadline)} ({days_left} days remaining)"
        if deadline
        else f"{days_left} days remaining"
    )
    body = layout.compose(
        name,
        "This is an urgent reminder that you have an outstanding Incomplete "
        "(INC) grade in your academic record.",
        "Deficiency details:\n"
        + layout.details(
            [
                ("Subject", _course(payload)),
                ("Term incurred", payload.get("term")),
                ("Instructor", payload.get("instructor_name")),
                ("Deadline", deadline_text),
            ]
        ),
        "University rule (PUP Student Handbook):\nYou have "
        f"{settings.inc_completion_days} calendar days from the posting of the "
        "INC to complete your missing requirements.",
        "What happens if you miss the deadline?\nIf your requirements are not "
        "completed before the deadline, CBPUPSIS automatically converts the INC "
        "into a failing grade.",
        "What you can do now:\n"
        "1. Contact your instructor right away.\n"
        "2. Complete your missing projects, exams, or requirements.\n"
        "3. Ask your instructor to file the INC completion in CBPUPSIS for the "
        "College Dean's review.",
        layout.link("View my grades", _portal("/grades")),
        sign_off=layout.REGISTRAR,
    )
    return (
        layout.subject(
            f"Incomplete Grade Reminder: {days_left} Days Left",
            prefix=layout.URGENT_PREFIX,
        ),
        body,
    )


def _standing_result(payload: Payload, name: str | None = None) -> tuple[str, str]:
    tier = str(payload["standing"])
    reduction = int(str(payload.get("unit_reduction") or 0))
    meaning = [str(payload["consequence"])] if payload.get("consequence") else []
    if reduction:
        meaning.append(f"Your maximum enrollment load is reduced by {reduction} units.")
    if payload.get("appealable"):
        appeal = (
            "You may file a standing appeal from the student portal. The College "
            "Dean reviews it, and you are emailed the decision.\n\n"
            + layout.link("Review my standing or file an appeal", _portal("/standing"))
        )
    else:
        appeal = layout.link("Review my standing", _portal("/standing"))
    body = layout.compose(
        name,
        f"The University has evaluated your academic standing for {_term(payload)}.",
        f"Your scholastic status: {tier}",
        ("What this means for you:\n" + "\n".join(meaning)) if meaning else None,
        "Please talk to your adviser or Department Chairperson about your study "
        "plan for next term.",
        appeal,
        sign_off=layout.VPAA,
    )
    return layout.subject(f"Academic Standing Evaluation: {tier}"), body


def _evaluation_open(payload: Payload, name: str | None = None) -> tuple[str, str]:
    pending = payload.get("pending_count")
    opens, closes = payload.get("opens_at"), payload.get("closes_at")
    period = (
        f"{_long_date(opens)} to {_long_date(closes)}" if opens and closes else None
    )
    body = layout.compose(
        name or "Iskolar ng Bayan",
        "The Student Evaluation of Teaching Performance is now open for "
        f"{_term(payload)}.",
        "Your honest feedback helps improve teaching quality and curriculum "
        "delivery at PUP.",
        "Evaluation info:\n"
        + layout.details(
            [
                ("Open period", period),
                ("Pending evaluations", f"{pending} classes" if pending else None),
            ]
        ),
        "Your answers are anonymous:\nCBPUPSIS stores your answers apart from the "
        "record that you evaluated a class, so no result can be traced back to "
        "you. Faculty see only combined results, and only for classes with at "
        f"least {settings.evaluation_min_responses} answers.",
        layout.link("Start faculty evaluations", _portal("/evaluations")),
        sign_off=layout.VPAA,
    )
    return layout.subject("Action Required: Complete Faculty Evaluations"), body


@dataclass(frozen=True)
class StudentEmailTemplate:
    """One student email: what triggers it and how it is keyed and worded."""

    name: str
    #: The domain event that queues this email.
    source_event: str
    #: Builds the ``<id>`` part of the dedupe key from the source payload.
    key_id: Callable[[Payload], str]
    #: ``render(payload, name=None)`` returns (subject, body).
    render: Renderer
    #: Notification type whose email preference this follows. ``None`` means
    #: the email is always sent.
    preference_type: str | None = None

    @property
    def email_event(self) -> str:
        return f"{EMAIL_EVENT_PREFIX}{self.name}"


#: Source payloads (all ids as strings; ``user_id`` is the student). Fields in
#: brackets are optional and only enrich the wording:
#:
#: - ``grading.grades_finalized``: section_id, course_code, section_name,
#:   [course_title, instructor_name].
#: - ``enrollment.officially_enrolled``: enrollment_id, term_id, [term,
#:   student_number, program, total_units]; the tuition assessment also needs
#:   amount_assessed, subsidy_applied, net_payable, [amount_paid, balance,
#:   due_date], amounts as decimal strings.
#: - ``billing.payment_settled``: payment_id, amount, reference, new_balance.
#: - ``billing.account_overdue``: billing_account_id, amount, due_date (ISO).
#: - ``enrollment.add_drop_decided``: request_id, state, [term, remarks,
#:   reviewer_position, courses: [{action, course_code, course_title}]].
#: - ``enrollment.overload_decided``: overload_request_id, state, [term,
#:   requested_units, submitted_on, remarks, reviewer_position].
#: - ``grading.inc_deadline_reminder``: inc_id, threshold_days, days_left,
#:   [deadline, course_code, course_title, term, instructor_name].
#: - ``academic_standing.evaluated``: standing_id, standing, [term,
#:   unit_reduction, consequence, appealable].
#: - ``evaluations.period_open``: period_id, [term, opens_at, closes_at,
#:   pending_count].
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
            name=TUITION_ASSESSMENT_EMAIL,
            source_event=OFFICIALLY_ENROLLED_EVENT,
            key_id=lambda p: str(p["enrollment_id"]),
            render=_tuition_assessment,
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
        StudentEmailTemplate(
            name=ADD_DROP_RESULT_EMAIL,
            source_event=ADD_DROP_DECIDED_EVENT,
            key_id=lambda p: str(p["request_id"]),
            render=_add_drop_result,
            preference_type=ADD_DROP_DECIDED_EVENT,
        ),
        StudentEmailTemplate(
            name=OVERLOAD_RESULT_EMAIL,
            source_event=OVERLOAD_DECIDED_EVENT,
            key_id=lambda p: str(p["overload_request_id"]),
            render=_overload_result,
            preference_type=OVERLOAD_DECIDED_EVENT,
        ),
        StudentEmailTemplate(
            name=INC_REMINDER_EMAIL,
            source_event=INC_DEADLINE_REMINDER_EVENT,
            # Once per INC per threshold (90, 30, 7 days).
            key_id=lambda p: f"{p['inc_id']}@{p['threshold_days']}",
            render=_inc_reminder,
            preference_type=INC_DEADLINE_REMINDER_EVENT,
        ),
        StudentEmailTemplate(
            name=STANDING_RESULT_EMAIL,
            source_event=STANDING_EVALUATED_EVENT,
            # Once per stored standing per tier: a changed tier is a new notice.
            key_id=lambda p: f"{p['standing_id']}@{p['standing']}",
            render=_standing_result,
            preference_type=STANDING_EVALUATED_EVENT,
        ),
        StudentEmailTemplate(
            name=EVALUATION_OPEN_EMAIL,
            source_event=EVALUATION_PERIOD_OPEN_EVENT,
            key_id=lambda p: str(p["period_id"]),
            render=_evaluation_open,
            preference_type=EVALUATION_PERIOD_OPEN_EVENT,
        ),
    )
}

_BY_SOURCE: dict[str, tuple[StudentEmailTemplate, ...]] = {}
for _template in TEMPLATES.values():
    _BY_SOURCE[_template.source_event] = (
        *_BY_SOURCE.get(_template.source_event, ()),
        _template,
    )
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
    """Stage this event's emails unless already staged. Commits.

    Returns whether any email was staged. A payload missing a field a template
    needs is an emitter bug that no retry fixes, so that template is logged and
    skipped rather than raised; the event's other templates still go.
    """
    staged = False
    for template in _BY_SOURCE[event.name]:
        try:
            key = dedupe_key(template, event.payload)
            template.render(event.payload)
        except (KeyError, ValueError, TypeError, ArithmeticError):
            logger.error(
                "Student email payload incomplete; not queued",
                extra={
                    "template": template.name,
                    "source_message_id": str(message_id),
                },
            )
            continue
        staged = (
            await publish_once(
                db,
                Event(name=template.email_event, payload=dict(event.payload)),
                key=key,
            )
            or staged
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

    subject, body = template.render(
        event.payload, name=user.full_name or user.display_name
    )
    if not await send_email(to=user.email, subject=subject, body=body):
        # No receipt was staged, so the worker's failure commit records only
        # the attempt and the retry sends again.
        raise StudentEmailDeliveryError(template.name)
    add_receipt(db, message_id, Channel.EMAIL)
    await db.commit()
    return True
