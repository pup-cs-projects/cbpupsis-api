"""Fixed values for the notifications domain.

Permission actions are constants because a typo in a literal at a call site 403s
for every user, silently. As an import it fails at startup instead.

Column lengths are defined beside their columns in
``cbpupsis_database.models.notifications`` and re-exported here, so a schema validates
against the number the column holds: one admitting more would be a 500 at INSERT
rather than a validation error.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from cbpupsis_database.models.notifications import (
    TYPE_MAX_LENGTH as TYPE_MAX_LENGTH,
)

#: Reading and clearing your OWN notifications needs no permission — it is what
#: having an account means, the same way ``GET /users/me`` is not gated. Only
#: crossing ownership does, so these are the only two actions here.
READ_ALL_NOTIFICATION = "ReadAllNotification"
MANAGE_NOTIFICATION_DELIVERY = "ManageNotificationDelivery"

BODY_MAX_LENGTH = 2000


class Channel(StrEnum):
    """Where a notification can be delivered.

    A ``StrEnum`` so it compares equal to the strings stored in preference rows
    and delivery receipts, without those columns needing a database enum that
    would make adding a channel a migration.
    """

    EMAIL = "email"
    IN_APP = "in_app"
    # PUSH and SMS are deliberately absent. Adding one is a new Channel
    # implementation plus an entry here — see channels.py.


#: US-ADM-004 student emails. Each is staged as ``email.<template>`` and keyed
#: ``<template>:<id>:<student>``; see student_emails.py.
EMAIL_EVENT_PREFIX = "email."
GRADES_POSTED_EMAIL = "grades_posted"
ENROLLMENT_CONFIRMED_EMAIL = "enrollment_confirmed"
PAYMENT_RECEIPT_EMAIL = "payment_receipt"
PAYMENT_OVERDUE_EMAIL = "payment_overdue"
#: The rest of the BA template set ("CBPUPSIS Privacy Policy, Terms of Use, and
#: Email Templates"), on the same exactly-once path.
TUITION_ASSESSMENT_EMAIL = "tuition_assessment"
ADD_DROP_RESULT_EMAIL = "add_drop_result"
OVERLOAD_RESULT_EMAIL = "overload_result"
INC_REMINDER_EMAIL = "inc_reminder"
STANDING_RESULT_EMAIL = "standing_result"
EVALUATION_OPEN_EMAIL = "evaluation_open"

#: The source events those emails listen for. Literals rather than imports:
#: a domain may import another domain only through its service or client, and
#: the event name is the contract between them, as in NOTIFICATION_TYPES below.
GRADES_FINALIZED_EVENT = "grading.grades_finalized"
OFFICIALLY_ENROLLED_EVENT = "enrollment.officially_enrolled"
#: Published by billing when a payment settles (`_settle_locked`).
PAYMENT_SETTLED_EVENT = "billing.payment_settled"
ACCOUNT_OVERDUE_EVENT = "billing.account_overdue"
ADD_DROP_DECIDED_EVENT = "enrollment.add_drop_decided"
OVERLOAD_DECIDED_EVENT = "enrollment.overload_decided"
#: Published by the daily INC job at 90, 30, and 7 days before the deadline.
INC_DEADLINE_REMINDER_EVENT = "grading.inc_deadline_reminder"
#: Published by the term-close standing job when a student's tier changes.
STANDING_EVALUATED_EVENT = "academic_standing.evaluated"
#: Published by the daily evaluation job while a period is open.
EVALUATION_PERIOD_OPEN_EVENT = "evaluations.period_open"
MFA_ENABLED_EVENT = "auth.mfa_enabled"


@dataclass(frozen=True)
class NotificationTypeSpec:
    """What a notification type is and how it is delivered by default."""

    #: Channels used when the user has expressed no preference. Absence of a
    #: preference row means "the default", so a type added later applies
    #: immediately to every existing user without a backfill.
    default_channels: tuple[Channel, ...]
    #: Whether a user may switch it off. **False for security notices**: a
    #: password-changed alert is the signal that surfaces an account takeover to
    #: its victim, so it must not be silenceable. Encoding that as data next to
    #: the channel list stops an opt-out UI from accidentally covering it.
    optional: bool = True
    #: Channels that stay on even when the type is optional: a grade posting
    #: may be switched off by email, but the in-app entry is the record that
    #: a grade exists, so it cannot be.
    locked_channels: tuple[Channel, ...] = ()
    #: The student email template (``student_emails.py``) that sends this
    #: type's email exactly once. When set, the generic pipeline delivers
    #: only the other channels, so the email is never sent twice.
    email_template: str | None = None


#: Every notification type the application understands, and how it is delivered.
#:
#: The dict is the source of truth for both the channel default and whether the
#: type is opt-outable — the same "declare it as data" approach the IAM seed
#: takes with permissions.
NOTIFICATION_TYPES: dict[str, NotificationTypeSpec] = {
    # US-ADM-004: an overdue notice is always sent, once per due date.
    ACCOUNT_OVERDUE_EVENT: NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP),
        optional=False,
        email_template=PAYMENT_OVERDUE_EMAIL,
    ),
    "enrollment.waiver_decided": NotificationTypeSpec(
        default_channels=(Channel.IN_APP,), optional=False
    ),
    "item.created": NotificationTypeSpec(default_channels=(Channel.IN_APP,)),
    "user.deactivated": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    "user.reactivated": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    # The signal that surfaces an account takeover to its victim, so it is not
    # opt-outable and never will be.
    "auth.password_changed": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    "auth.account_locked": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    # Template 2: the owner hears when a second factor is enrolled, because an
    # attacker enrolling their own authenticator is a takeover signal.
    MFA_ENABLED_EVENT: NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    #: The periodic summary. Optional, unlike the security notices — a digest
    #: is a convenience, and a user who does not want one should be able to say
    #: so.
    "notifications.digest": NotificationTypeSpec(default_channels=(Channel.EMAIL,)),
    "enrollment.confirmed": NotificationTypeSpec(default_channels=(Channel.IN_APP,)),
    # Templates 7 and 12: the decision is emailed once, following the
    # student's email preference; the in-app entry is always created.
    OVERLOAD_DECIDED_EVENT: NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP),
        locked_channels=(Channel.IN_APP,),
        email_template=OVERLOAD_RESULT_EMAIL,
    ),
    ADD_DROP_DECIDED_EVENT: NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP),
        locked_channels=(Channel.IN_APP,),
        email_template=ADD_DROP_RESULT_EMAIL,
    ),
    # US-ADM-004: the email follows the student's preference; the in-app
    # entry is always created.
    GRADES_FINALIZED_EVENT: NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP),
        locked_channels=(Channel.IN_APP,),
        email_template=GRADES_POSTED_EMAIL,
    ),
    "faculty.roster_updated": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP)
    ),
    "faculty.deadline_reminder": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP)
    ),
    "faculty.system_announcement": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP)
    ),
    "grading.inc_completion_decided": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    "grading.inc_expired": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    # Template 9: not opt-outable, like the expiry it warns about.
    INC_DEADLINE_REMINDER_EVENT: NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP),
        optional=False,
        email_template=INC_REMINDER_EMAIL,
    ),
    # Template 10: a standing restricts enrollment, so the notice is mandatory.
    STANDING_EVALUATED_EVENT: NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP),
        optional=False,
        email_template=STANDING_RESULT_EMAIL,
    ),
    # Template 11: a reminder, so the email follows the student's preference.
    EVALUATION_PERIOD_OPEN_EVENT: NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP),
        locked_channels=(Channel.IN_APP,),
        email_template=EVALUATION_OPEN_EMAIL,
    ),
    #: Sent to every Superadmin when the daily database backup fails
    #: (US-ADM-001). Not opt-outable: a silent backup failure is how a team
    #: finds out it has no backup on the day it needs one.
    "superadmin.backup_failed": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    "academic_standing.appeal_decided": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    "form.shift_request_decided": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    #: US-FORM-002: the student is emailed the decision and remarks; both
    #: parties hear when an appeal goes to the Chair; the faculty member hears
    #: when a Chair's approval needs a Correction of Entry. No mark in any body.
    "grade_appeals.decided": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    "grade_appeals.escalated": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
    "grade_appeals.correction_required": NotificationTypeSpec(
        default_channels=(Channel.EMAIL, Channel.IN_APP), optional=False
    ),
}

#: The outbox event names this domain handles. Registered by subscribers.py, and
#: kept explicit rather than "everything" for the same reason AUDITED_EVENTS is:
#: notifying on an event nobody chose to notify on is how users get spammed.
NOTIFIED_EVENTS: tuple[str, ...] = tuple(NOTIFICATION_TYPES)
