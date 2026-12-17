"""Render an event into the words a user reads.

Separate from the channels so every channel shows the same text, and so a
template failure happens once per message rather than once per channel.

Plain strings in a dict, in the spirit of ``core/emails/templates.py``: a
template engine would be a dependency and a file-loading concern for a handful
of fixed messages.
"""

from __future__ import annotations

from cbpupsis_core.events import Event
from cbpupsis_shared.domains.notifications.channels import RenderedNotification

#: event name -> (title, body). A type absent here falls back to a generic
#: message rather than raising: a missing template must not stop a security
#: notice from going out, and an ugly notification beats a silent one.
MESSAGES_BY_EVENT: dict[str, tuple[str, str]] = {
    "billing.account_overdue": (
        "Your student account is overdue",
        "Your student account has an overdue balance. Open your account "
        "to review the amount due and payment details.",
    ),
    "enrollment.waiver_decided": (
        "Your waiver request was reviewed",
        "A decision was recorded on your prerequisite waiver request.",
    ),
    "item.created": (
        "New item created",
        "An item you own was created successfully.",
    ),
    "user.deactivated": (
        "Your account was deactivated",
        "Your account has been deactivated. If this was not you, contact support "
        "immediately.",
    ),
    "user.reactivated": (
        "Your account was reactivated",
        "Your account has been reactivated and you can sign in again.",
    ),
    "auth.password_changed": (
        "Your password was changed",
        "Your password was just changed. If this was not you, reset your "
        "password immediately and contact support.",
    ),
    "auth.account_locked": (
        "Your account was temporarily locked",
        "Your account was locked for 15 minutes after repeated failed sign-in "
        "attempts. If this was not you, contact support immediately.",
    ),
    "notifications.digest": (
        "Your periodic summary",
        "Here is what happened since your last summary.",
    ),
    "enrollment.confirmed": (
        "Enrollment submitted",
        "Your selected course sections have been reserved and are pending "
        "finalization.",
    ),
    "enrollment.overload_decided": (
        "Overload request decided",
        "A College Dean has decided your overload request.",
    ),
    "enrollment.add_drop_decided": (
        "Add and drop request decided",
        "Your add and drop request has been decided.",
    ),
    "grading.grades_finalized": (
        "Grades available",
        "Your finalized grade for this course is now available.",
    ),
    "faculty.roster_updated": (
        "Class roster updated",
        "A student add or drop updated one of your assigned course rosters.",
    ),
    "faculty.deadline_reminder": (
        "Submission deadline reminder",
        "An upcoming grading or form submission deadline requires your attention.",
    ),
    "faculty.system_announcement": (
        "System announcement",
        "There is a new portal maintenance or institutional announcement.",
    ),
    "grading.inc_completion_decided": (
        "Incomplete completion reviewed",
        "A College Dean has reviewed an Incomplete completion request.",
    ),
    "superadmin.backup_failed": (
        "Scheduled database backup failed",
        "The scheduled database backup failed. Check the backup worker logs.",
    ),
    "grading.inc_expired": (
        "Incomplete grade expired",
        "An Incomplete grade passed its 365-day completion window. "
        "Sign in to the portal to see your record.",
    ),
    "academic_standing.appeal_decided": (
        "Academic standing appeal reviewed",
        "A College Dean has decided your academic standing appeal.",
    ),
    "form.shift_request_decided": (
        "Shift request updated",
        "A decision was recorded on your program shift request.",
    ),
    "grade_appeals.decided": (
        "Grade appeal decided",
        "Your grade appeal has been decided.",
    ),
    "grade_appeals.escalated": (
        "Grade appeal sent to the Department Chair",
        "A grade appeal had no faculty decision in 14 days and was sent to the "
        "Department Chair.",
    ),
    "grade_appeals.correction_required": (
        "Grade appeal approved: file a Correction of Entry",
        "The Department Chair approved a grade appeal on your section. Approval "
        "does not change the mark; file a Correction of Entry to change it.",
    ),
}


def render(event: Event) -> RenderedNotification:
    """Return the title and body for ``event``."""
    title, body = MESSAGES_BY_EVENT.get(
        event.name, ("Notification", f"Something happened: {event.name}")
    )
    if event.name in {"enrollment.overload_decided", "enrollment.add_drop_decided"}:
        entity = "overload" if "overload" in event.name else "add and drop"
        state = str(event.payload.get("state", "DECIDED")).replace("_", " ").title()
        remarks = event.payload.get("remarks")
        title = f"{entity.capitalize()} request {state.lower()}"
        body = f"Your {entity} request was {state.lower()}."
        if remarks:
            body += f" Remarks: {remarks}"
    elif event.name == "grading.grades_finalized":
        course_code = event.payload.get("course_code")
        section_name = event.payload.get("section_name")
        if course_code and section_name:
            title = f"Grades available for {course_code}"
            body = (
                f"Your finalized grade for {course_code} ({section_name}) "
                "is now available."
            )
    elif event.name == "grading.inc_completion_decided":
        state = str(event.payload.get("state", "DECIDED")).upper()
        course_code = event.payload.get("course_code") or "your course"
        remarks = event.payload.get("remarks")
        if state == "ENDORSED":
            # No mark in the body: email goes through Resend, and grades stay in
            # the portal (BR-AUTH-007, RA 10173).
            title = f"Incomplete completion endorsed for {course_code}"
            body = (
                f"The Incomplete completion for {course_code} was endorsed. "
                "Sign in to the portal to see your grade."
            )
        else:
            title = f"Incomplete completion rejected for {course_code}"
            body = f"The Incomplete completion for {course_code} was rejected."
        if remarks:
            body += f" Remarks: {remarks}"
    elif event.name == "superadmin.backup_failed":
        reason = event.payload.get("reason") or "unknown reason"
        failed_at = event.payload.get("failed_at") or "an unknown time"
        run_key = event.payload.get("run_key") or "the daily backup"
        body = (
            f"The scheduled database backup ({run_key}) failed at {failed_at}. "
            f"Reason: {reason}. No backup was stored for this run; check the "
            "backup worker logs and run it again."
        )
    elif event.name == "grading.inc_expired":
        course_code = event.payload.get("course_code") or "a course"
        title = f"Incomplete grade expired for {course_code}"
        body = (
            f"The Incomplete mark for {course_code} was not completed before its "
            "deadline. Sign in to the portal to see your grade."
        )
    elif event.name == "academic_standing.appeal_decided":
        state = str(event.payload.get("state", "DECIDED")).upper()
        remarks = event.payload.get("remarks")
        verb = "granted" if state == "GRANTED" else "denied"
        title = f"Academic standing appeal {verb}"
        body = f"Your academic standing appeal has been {verb}."
        if remarks:
            body += f" Remarks: {remarks}"
    elif event.name == "form.shift_request_decided":
        step = str(event.payload.get("step") or "REVIEW").replace("_", " ").title()
        decision = str(event.payload.get("decision") or "DECIDED").upper()
        target_code = event.payload.get("target_program_code") or "target program"
        remarks = event.payload.get("remarks")
        title = f"Shift request {decision.lower()} ({step})"
        body = (
            f"Your shift request to {target_code} was {decision.lower()} at step "
            f"{step}."
        )
        if remarks:
            body += f" Remarks: {remarks}"
    elif event.name.startswith("grade_appeals."):
        title, body = _grade_appeal_message(event, title, body)
    return RenderedNotification(
        notification_type=event.name,
        title=title,
        body=body,
        payload=dict(event.payload),
    )


def _grade_appeal_message(event: Event, title: str, body: str) -> tuple[str, str]:
    """Name the course, never the mark: email leaves through Resend (RA 10173)."""
    course_code = event.payload.get("course_code") or "your course"
    if event.name == "grade_appeals.decided":
        approved = str(event.payload.get("state", "")).upper() == "APPROVED"
        verb = "approved" if approved else "rejected"
        title = f"Grade appeal {verb} for {course_code}"
        body = f"Your grade appeal for {course_code} was {verb}."
        if approved:
            body += (
                " Approval does not change the mark by itself; your faculty member "
                "files a Correction of Entry if the grade changes."
            )
        remarks = event.payload.get("remarks")
        if remarks:
            body += f" Remarks: {remarks}"
    elif event.name == "grade_appeals.escalated":
        title = f"Grade appeal for {course_code} sent to the Department Chair"
        body = (
            f"The grade appeal for {course_code} had no faculty decision in 14 "
            "days and is now with the Department Chair."
        )
    elif event.name == "grade_appeals.correction_required":
        title = f"Grade appeal approved for {course_code}: file a Correction of Entry"
        body = (
            f"The Department Chair approved a grade appeal for {course_code}. "
            "Approval does not change the mark; file a Correction of Entry to "
            "change it."
        )
    return title, body
