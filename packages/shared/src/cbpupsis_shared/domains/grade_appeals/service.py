"""Grade appeal rules: filing, faculty decision, escalation, and Chair decision.

An appeal never changes a mark (AC-FORM-002.8). Approving one only records the
decision; the faculty member then files a Correction of Entry (US-FAC-002).
"""

from __future__ import annotations

import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.events import Event
from cbpupsis_core.logging import logged
from cbpupsis_shared.domains.audit import client as audit
from cbpupsis_shared.domains.auth.exceptions import (
    InsufficientRoleError,
    ResourceNotFoundError,
)
from cbpupsis_shared.domains.curriculum import client as curriculum
from cbpupsis_shared.domains.grade_appeals import repository
from cbpupsis_shared.domains.grade_appeals.constants import (
    CORRECTION_OF_ENTRY_NOTICE,
    DECISION_APPROVE,
    ESCALATION_DAYS,
    EVIDENCE_EXTENSIONS,
    GRADE_APPEAL_CORRECTION_REQUIRED_EVENT,
    GRADE_APPEAL_DECIDED_ACTION,
    GRADE_APPEAL_DECIDED_EVENT,
    GRADE_APPEAL_ESCALATED_ACTION,
    GRADE_APPEAL_ESCALATED_EVENT,
    GRADE_APPEAL_FILED_ACTION,
    MAX_REASON_LENGTH,
    OPEN_STATUSES,
    STATUS_APPROVED,
    STATUS_PENDING_CHAIR,
    STATUS_PENDING_FACULTY,
    STATUS_REJECTED,
)
from cbpupsis_shared.domains.grade_appeals.evidence import (
    check_evidence_size,
    inspect_evidence,
)
from cbpupsis_shared.domains.grade_appeals.exceptions import (
    GradeAppealAlreadyDecidedError,
    GradeAppealAlreadyOpenError,
    GradeAppealRemarksRequiredError,
    GradeAppealValidationError,
)
from cbpupsis_shared.domains.grade_appeals.schemas import (
    GradeAppealDecision,
    GradeAppealDecisionRead,
    GradeAppealEscalationResult,
    GradeAppealEvidence,
    GradeAppealPage,
    GradeAppealRead,
    GradeAppealReviewRead,
)
from cbpupsis_shared.domains.grading import client as grading
from cbpupsis_shared.domains.sections import client as sections
from cbpupsis_shared.domains.users import client as users
from cbpupsis_shared.outbox import publish_transactional

MANILA = ZoneInfo("Asia/Manila")
ADMIN_POSITIONS = frozenset({"chairperson", "dean", "registrar"})
TARGET_TYPE = "grade_appeal"


def _now() -> datetime:
    return datetime.now(UTC)


def _utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    # SQLite drops the zone; every stored instant is UTC.
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def _hydrate(
    db: AsyncSession, rows: list, *, with_student: bool
) -> list[GradeAppealReviewRead] | list[GradeAppealRead]:
    if not rows:
        return []
    section_map = {
        s.id: s
        for s in await sections.record_sections(db, {r.section_id for r in rows})
    }
    course_map = {
        c.id: c
        for c in await curriculum.record_courses(
            db, {s.course_id for s in section_map.values()}
        )
    }
    identities = (
        await users.overload_student_identities(db, {r.student_id for r in rows})
        if with_student
        else {}
    )
    reads = []
    for row in rows:
        section = section_map.get(row.section_id)
        course = course_map.get(section.course_id) if section is not None else None
        values = {
            "appeal_id": row.id,
            "section_id": row.section_id,
            "academic_term_id": section.academic_term_id if section else None,
            "course_code": course.course_code if course else None,
            "course_title": course.title if course else None,
            "section_name": section.section_name if section else None,
            "posted_mark": row.posted_mark,
            "reason": row.reason,
            "status": row.status,
            "remarks": row.remarks,
            "decided_at": _utc(row.decided_at),
            "escalated_at": _utc(row.escalated_at),
            "filed_at": _utc(row.created_at),
            "evidence_content_type": row.evidence_content_type,
            "evidence_size": row.evidence_size,
            "correction_of_entry_required": row.status == STATUS_APPROVED,
        }
        if with_student:
            identity = identities.get(row.student_id)
            values.update(
                student_id=row.student_id,
                student_number=identity.student_number if identity else None,
                student_name=identity.full_name if identity else None,
                department=row.department,
                college=row.college,
            )
            reads.append(GradeAppealReviewRead(**values))
        else:
            reads.append(GradeAppealRead(**values))
    return reads


def _stage_audit(
    db: AsyncSession,
    row,
    *,
    action: str,
    actor_id: uuid.UUID | None,
    role: str,
    old_status: str | None,
    now: datetime,
    client_ip: str | None = None,
) -> None:
    """Every status change: actor, old status, new status, and time."""
    audit.stage(
        db,
        action=action,
        actor_id=actor_id,
        target_type=TARGET_TYPE,
        target_id=row.id,
        occurred_at=now,
        prior_state={"status": old_status},
        new_state={"status": row.status},
        payload={
            "actorId": str(actor_id) if actor_id else None,
            "role": role,
            "oldStatus": old_status,
            "newStatus": row.status,
            "timestamp": now.isoformat(),
            "clientIp": client_ip,
            # Free text stays out of the audit trail (RA 10173).
            "reason": "[MASKED]",
            "remarks": "[MASKED]",
        },
    )


async def _course_code(db: AsyncSession, section_id: uuid.UUID) -> str | None:
    [section] = await sections.record_sections(db, {section_id}) or [None]
    if section is None:
        return None
    courses = await curriculum.record_courses(db, {section.course_id})
    return courses[0].course_code if courses else None


def _publish(db: AsyncSession, name: str, user_id, row, **extra) -> None:
    if user_id is None:
        return
    publish_transactional(
        db,
        Event(
            name=name,
            payload={
                "user_id": str(user_id),
                "appeal_id": str(row.id),
                "state": row.status,
                **extra,
            },
        ),
    )


@logged("grade_appeals.file_appeal", fields=("student_id", "section_id"))
async def file_appeal(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    section_id: uuid.UUID,
    reason: str | None,
    content: bytes,
    client_ip: str | None = None,
) -> GradeAppealRead:
    """File an appeal on the caller's own posted grade (AC-FORM-002.2 to .5)."""
    try:
        # Ownership first, so a probe on someone else's grade learns nothing.
        grade = await grading.posted_grade_for(
            db, student_id=student_id, section_id=section_id
        )
        if grade is None:
            raise ResourceNotFoundError
        reason = (reason or "").strip()
        if not reason:
            raise GradeAppealValidationError(
                "reason: enter why you are appealing this grade.",
                response_fields={"field": "reason"},
            )
        if len(reason) > MAX_REASON_LENGTH:
            raise GradeAppealValidationError(
                f"reason: use at most {MAX_REASON_LENGTH} characters.",
                response_fields={"field": "reason", "maxLength": MAX_REASON_LENGTH},
            )
        check_evidence_size(content)
        content_type = await asyncio.to_thread(inspect_evidence, content)
        existing = await repository.get_open_appeal_for_grade(
            db, grade.grade_id, OPEN_STATUSES
        )
        if existing is not None:
            raise GradeAppealAlreadyOpenError(existing.id)

        [section] = await sections.record_sections(db, {section_id})
        course = await curriculum.get_course_read(db, section.course_id)
        now = _now()
        row = repository.stage_appeal(
            db,
            id=uuid.uuid4(),
            student_id=student_id,
            section_id=section_id,
            grade_id=grade.grade_id,
            faculty_id=section.faculty_id,
            department=(course.department or None) if course else None,
            college=(course.college or None) if course else None,
            posted_mark=grade.final_grade,
            reason=reason,
            evidence_content=content,
            evidence_content_type=content_type,
            evidence_size=len(content),
            evidence_sha256=hashlib.sha256(content).hexdigest(),
            status=STATUS_PENDING_FACULTY,
            created_at=now,
        )
        try:
            await db.flush()
        except IntegrityError:
            # A concurrent filing won the partial unique index.
            await db.rollback()
            other = await repository.get_open_appeal_for_grade(
                db, grade.grade_id, OPEN_STATUSES
            )
            raise GradeAppealAlreadyOpenError(other.id if other else None) from None
        _stage_audit(
            db,
            row,
            action=GRADE_APPEAL_FILED_ACTION,
            actor_id=student_id,
            role="student",
            old_status=None,
            now=now,
            client_ip=client_ip,
        )
        [result] = await _hydrate(db, [row], with_student=False)
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise


@logged("grade_appeals.get_student_appeal", fields=("student_id", "appeal_id"))
async def get_student_appeal(
    db: AsyncSession, *, student_id: uuid.UUID, appeal_id: uuid.UUID
) -> GradeAppealRead:
    """Return one of the caller's own appeals, or an opaque 404."""
    row = await repository.get_appeal(db, appeal_id)
    if row is None or row.student_id != student_id:
        raise ResourceNotFoundError
    [result] = await _hydrate(db, [row], with_student=False)
    return result


@logged("grade_appeals.list_student_appeals", fields=("student_id",))
async def list_student_appeals(
    db: AsyncSession, *, student_id: uuid.UUID
) -> list[GradeAppealRead]:
    """Every appeal the caller filed, newest first. No reviewer id."""
    rows = await repository.list_student_appeals(db, student_id)
    return await _hydrate(db, rows, with_student=False)


async def _evidence(db: AsyncSession, row) -> GradeAppealEvidence:
    content = await repository.get_evidence_content(db, row.id)
    extension = EVIDENCE_EXTENSIONS.get(row.evidence_content_type)
    if content is None or extension is None:
        raise ResourceNotFoundError
    return GradeAppealEvidence(
        content=content,
        content_type=row.evidence_content_type,
        filename=f"grade-appeal-evidence.{extension}",
    )


def _page_args(limit: int, offset: int) -> None:
    if not 1 <= limit <= 100 or offset < 0:
        raise GradeAppealValidationError("Invalid pagination.")


@logged("grade_appeals.list_faculty_appeals", fields=("faculty_id",))
async def list_faculty_appeals(
    db: AsyncSession, *, faculty_id: uuid.UUID, limit: int = 50, offset: int = 0
) -> GradeAppealPage:
    """List appeals on the sections the caller is the faculty of record for."""
    _page_args(limit, offset)
    rows, total = await repository.appeal_page(
        db, faculty_id=faculty_id, limit=limit, offset=offset
    )
    items = await _hydrate(db, rows, with_student=True)
    return GradeAppealPage(items=items, total=total, limit=limit, offset=offset)


@logged("grade_appeals.get_faculty_appeal_evidence", fields=("faculty_id", "appeal_id"))
async def get_faculty_appeal_evidence(
    db: AsyncSession, *, faculty_id: uuid.UUID, appeal_id: uuid.UUID
) -> GradeAppealEvidence:
    """The evidence file of an appeal in :func:`list_faculty_appeals`, else 404."""
    row = await repository.get_appeal(db, appeal_id)
    if row is None or row.faculty_id != faculty_id:
        raise ResourceNotFoundError
    return await _evidence(db, row)


async def _decide(
    db: AsyncSession,
    row,
    *,
    decision: GradeAppealDecision,
    actor_id: uuid.UUID,
    role: str,
    client_ip: str | None,
) -> GradeAppealDecisionRead:
    if decision.decision != DECISION_APPROVE and not decision.remarks:
        raise GradeAppealRemarksRequiredError
    old_status, now = row.status, _now()
    row.status = (
        STATUS_APPROVED if decision.decision == DECISION_APPROVE else (STATUS_REJECTED)
    )
    row.remarks = decision.remarks
    row.decided_by = actor_id
    row.decided_at = now
    _stage_audit(
        db,
        row,
        action=GRADE_APPEAL_DECIDED_ACTION,
        actor_id=actor_id,
        role=role,
        old_status=old_status,
        now=now,
        client_ip=client_ip,
    )
    course_code = await _course_code(db, row.section_id)
    _publish(
        db,
        GRADE_APPEAL_DECIDED_EVENT,
        row.student_id,
        row,
        course_code=course_code,
        remarks=row.remarks,
    )
    if row.status == STATUS_APPROVED and role != "faculty":
        # The Chair approved: the faculty of record still files the correction.
        _publish(
            db,
            GRADE_APPEAL_CORRECTION_REQUIRED_EVENT,
            row.faculty_id,
            row,
            course_code=course_code,
        )
    await db.flush()
    [read] = await _hydrate(db, [row], with_student=True)
    result = GradeAppealDecisionRead(
        **read.model_dump(),
        notice=CORRECTION_OF_ENTRY_NOTICE if row.status == STATUS_APPROVED else None,
    )
    await db.commit()
    return result


@logged("grade_appeals.decide_faculty_appeal", fields=("faculty_id", "appeal_id"))
async def decide_faculty_appeal(
    db: AsyncSession,
    *,
    faculty_id: uuid.UUID,
    appeal_id: uuid.UUID,
    decision: GradeAppealDecision,
    client_ip: str | None = None,
) -> GradeAppealDecisionRead:
    """The faculty member of record approves or rejects a Pending Faculty appeal."""
    try:
        row = await repository.get_appeal(db, appeal_id, lock=True)
        if row is None or row.faculty_id != faculty_id:
            raise ResourceNotFoundError
        if row.status != STATUS_PENDING_FACULTY:
            raise GradeAppealAlreadyDecidedError
        return await _decide(
            db,
            row,
            decision=decision,
            actor_id=faculty_id,
            role="faculty",
            client_ip=client_ip,
        )
    except Exception:
        await db.rollback()
        raise


def _admin_scope(
    *, position: str, department: str | None, college: str | None
) -> dict[str, str | None]:
    """Chair: own department. Dean: own college. Registrar: every appeal."""
    if position not in ADMIN_POSITIONS:
        raise InsufficientRoleError
    if position == "chairperson":
        # A Chair with no department sees nothing rather than everything.
        return {"department": department or "", "college": None}
    if position == "dean":
        return {"department": None, "college": college or ""}
    return {"department": None, "college": None}


@logged("grade_appeals.list_admin_appeals")
async def list_admin_appeals(
    db: AsyncSession,
    *,
    position: str,
    department: str | None,
    college: str | None,
    limit: int = 50,
    offset: int = 0,
) -> GradeAppealPage:
    """List escalated appeals in the caller's scope, newest first."""
    scope = _admin_scope(position=position, department=department, college=college)
    _page_args(limit, offset)
    rows, total = await repository.appeal_page(
        db, escalated_only=True, **scope, limit=limit, offset=offset
    )
    items = await _hydrate(db, rows, with_student=True)
    return GradeAppealPage(items=items, total=total, limit=limit, offset=offset)


@logged("grade_appeals.get_admin_appeal_evidence", fields=("appeal_id",))
async def get_admin_appeal_evidence(
    db: AsyncSession,
    *,
    position: str,
    department: str | None,
    college: str | None,
    appeal_id: uuid.UUID,
) -> GradeAppealEvidence:
    """The evidence file of an appeal in :func:`list_admin_appeals`, else 404."""
    scope = _admin_scope(position=position, department=department, college=college)
    row = await repository.get_appeal(db, appeal_id)
    if (
        row is None
        or row.escalated_at is None
        or scope["department"] not in {None, row.department}
        or scope["college"] not in {None, row.college}
    ):
        raise ResourceNotFoundError
    return await _evidence(db, row)


@logged("grade_appeals.decide_escalated_appeal", fields=("actor_id", "appeal_id"))
async def decide_escalated_appeal(
    db: AsyncSession,
    *,
    actor_id: uuid.UUID,
    position: str,
    department: str | None,
    college: str | None,
    appeal_id: uuid.UUID,
    decision: GradeAppealDecision,
    client_ip: str | None = None,
) -> GradeAppealDecisionRead:
    """The Department Chair decides an escalated appeal in their department."""
    try:
        if position != "chairperson":
            raise InsufficientRoleError
        scope = _admin_scope(position=position, department=department, college=college)
        row = await repository.get_appeal(db, appeal_id, lock=True)
        if (
            row is None
            or row.escalated_at is None
            or row.department != scope["department"]
        ):
            raise ResourceNotFoundError
        if row.status != STATUS_PENDING_CHAIR:
            raise GradeAppealAlreadyDecidedError(
                "This grade appeal has already been decided."
            )
        return await _decide(
            db,
            row,
            decision=decision,
            actor_id=actor_id,
            role=position,
            client_ip=client_ip,
        )
    except Exception:
        await db.rollback()
        raise


def escalation_cutoff(as_of: datetime) -> datetime:
    """The filing instant before which an appeal is 14 calendar days old.

    Calendar days count in Asia/Manila. An appeal filed on day D escalates on
    the run of day D + 14, never on D + 13, whatever the hour it was filed.
    """
    today = _utc(as_of).astimezone(MANILA).date()
    first_kept_day = today - timedelta(days=ESCALATION_DAYS - 1)
    return datetime.combine(first_kept_day, time.min, tzinfo=MANILA).astimezone(UTC)


@logged("grade_appeals.escalate_overdue_appeals")
async def escalate_overdue_appeals(
    db: AsyncSession, *, as_of: datetime | None = None
) -> GradeAppealEscalationResult:
    """Move every appeal still Pending Faculty after 14 days to Pending Chair.

    Safe to run more than once a day: an escalated appeal is no longer Pending
    Faculty, so a second run finds nothing. Notifies the student and the
    faculty member of each escalated appeal (AC-FORM-002.7).
    """
    now = _utc(as_of) if as_of is not None else _now()
    try:
        rows = await repository.list_overdue_pending_for_update(
            db, status=STATUS_PENDING_FACULTY, filed_before=escalation_cutoff(now)
        )
        for row in rows:
            old_status = row.status
            row.status = STATUS_PENDING_CHAIR
            row.escalated_at = now
            _stage_audit(
                db,
                row,
                action=GRADE_APPEAL_ESCALATED_ACTION,
                actor_id=None,
                role="system",
                old_status=old_status,
                now=now,
            )
            course_code = await _course_code(db, row.section_id)
            for recipient in (row.student_id, row.faculty_id):
                _publish(
                    db,
                    GRADE_APPEAL_ESCALATED_EVENT,
                    recipient,
                    row,
                    course_code=course_code,
                )
        await db.commit()
    except Exception:
        await db.rollback()
        raise
    return GradeAppealEscalationResult(escalated=len(rows), as_of=now)
