"""Business rules for academic standing computation, recomputation, and appeals."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core.config import settings
from cbpupsis_core.emails.layout import term_label
from cbpupsis_core.events import Event
from cbpupsis_core.exceptions import ForbiddenError
from cbpupsis_core.logging import logged
from cbpupsis_database.models.academic_standing import AcademicStandingRecord
from cbpupsis_shared.domains.academic_standing import repository
from cbpupsis_shared.domains.academic_standing.constants import (
    APPEAL_STATE_DENIED,
    APPEAL_STATE_GRANTED,
    APPEAL_STATE_PENDING,
    APPEALABLE_STANDING_TIERS,
    DEFICIENT_GRADES,
    ENROLLED_STATUSES,
    STANDING_APPEAL_DECIDED_ACTION,
    STANDING_APPEAL_DECIDED_EVENT,
    STANDING_APPEAL_FILED_ACTION,
    STANDING_APPEAL_GRANTED_CONSEQUENCE,
    STANDING_CONSEQUENCES,
    STANDING_EVALUATED_EVENT,
    STANDING_TIER_CHANGED_ACTION,
    WARNING_TIERS,
    StandingTier,
)
from cbpupsis_shared.domains.academic_standing.exceptions import (
    StandingAppealAlreadyDecidedError,
    StandingAppealAlreadyOpenError,
    StandingAppealNotAllowedError,
    StandingAppealValidationError,
    StandingDecisionRemarksRequiredError,
)
from cbpupsis_shared.domains.academic_standing.schemas import (
    CreateStandingAppealRequest,
    RecomputeStandingResult,
    StandingAppealRead,
    StandingComputationRead,
    StandingRead,
)
from cbpupsis_shared.domains.academics import client as academics
from cbpupsis_shared.domains.academics.schemas import AcademicTermRead
from cbpupsis_shared.domains.audit import client as audit
from cbpupsis_shared.domains.auth.exceptions import ResourceNotFoundError
from cbpupsis_shared.domains.curriculum import client as curriculum
from cbpupsis_shared.domains.enrollment import client as enrollment
from cbpupsis_shared.domains.grading import client as grading
from cbpupsis_shared.domains.grading.schemas import ScholasticStandingRead
from cbpupsis_shared.domains.sections import client as sections
from cbpupsis_shared.domains.users import client as users
from cbpupsis_shared.outbox import publish_transactional


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _resolve_uuid(value: object) -> uuid.UUID:
    raw = getattr(value, "id", value)
    if isinstance(raw, uuid.UUID):
        return raw
    return uuid.UUID(str(raw))


def _quantize_pct(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def unit_reduction_for(tier: StandingTier | str) -> int:
    """Return the enrollment unit reduction for ``tier`` from configuration."""
    resolved = tier if isinstance(tier, StandingTier) else StandingTier(tier)
    if resolved == StandingTier.WARNING_2:
        return settings.standing_unit_reduction_warning_2
    if resolved == StandingTier.PROBATION:
        return settings.standing_unit_reduction_probation
    return 0


def consequence_for(tier: StandingTier | str) -> str:
    """Return the plain-text consequence description for ``tier``."""
    resolved = tier if isinstance(tier, StandingTier) else StandingTier(tier)
    return STANDING_CONSEQUENCES[resolved]


def evaluate_standing_tier(
    deficiency_percentage: Decimal,
    *,
    prior_standing: str | None = None,
) -> StandingTier:
    """Determine standing tier from deficiency percentage and prior-term standing."""
    pct = _quantize_pct(deficiency_percentage)
    if pct <= Decimal("0.00"):
        return StandingTier.GOOD

    if pct <= settings.standing_warning_1_max_deficiency:
        base = StandingTier.WARNING_1
    elif pct <= settings.standing_warning_2_max_deficiency:
        base = StandingTier.WARNING_2
    elif pct <= settings.standing_probation_max_deficiency:
        base = StandingTier.PROBATION
    elif pct <= settings.standing_college_dropping_max_deficiency:
        base = StandingTier.COLLEGE_DROPPING
    else:
        base = StandingTier.UNIVERSITY_DISMISSAL

    prior: StandingTier | None = None
    if prior_standing:
        try:
            prior = StandingTier(prior_standing.strip())
        except ValueError:
            prior = None

    if (
        prior == StandingTier.PROBATION
        and pct >= settings.standing_probation_escalation_deficiency
    ):
        return StandingTier.UNIVERSITY_DISMISSAL
    if prior == StandingTier.PROBATION and base == StandingTier.PROBATION:
        return StandingTier.COLLEGE_DROPPING
    if prior in WARNING_TIERS and base in WARNING_TIERS:
        return StandingTier.PROBATION
    return base


def _compute_deficiency_pct(
    course_marks: list[tuple[Decimal, str]],
) -> Decimal:
    total_units = Decimal("0")
    deficient_units = Decimal("0")
    for units, raw_mark in course_marks:
        if units <= 0:
            continue
        total_units += units
        if raw_mark.strip().upper() in DEFICIENT_GRADES:
            deficient_units += units
    if total_units <= 0 or deficient_units <= 0:
        return Decimal("0.00")
    return _quantize_pct((deficient_units * Decimal("100")) / total_units)


def _chronological_terms(terms: list[AcademicTermRead]) -> list[AcademicTermRead]:
    return sorted(
        terms,
        key=lambda row: (
            row.start_date or datetime.min.date(),
            row.end_date or datetime.min.date(),
            str(row.id),
        ),
    )


@logged("academic_standing.compute_standing")
async def compute_standing(
    db: AsyncSession,
    student: uuid.UUID | object,
    term: uuid.UUID | object,
) -> StandingComputationRead:
    """Compute one student's academic standing for ``term`` from finalized marks."""
    student_id = _resolve_uuid(student)
    term_id = _resolve_uuid(term)

    target_term = await academics.get_term_by_id(db, term_id)
    if target_term is None:
        raise ResourceNotFoundError

    enrolled = await enrollment.list_term_course_enrollments(
        db, term_id, student_id=student_id
    )
    active = [
        item for item in enrolled if item.status.strip().lower() in ENROLLED_STATUSES
    ]
    marks_by_enrollment = await grading.list_published_marks_for_enrollments(
        db, [item.enrollment_id for item in active]
    )
    section_rows = {
        s.id: s
        for s in await sections.record_sections(
            db,
            {
                item.section_id
                for item in active
                if item.enrollment_id in marks_by_enrollment
            },
        )
    }
    course_rows = {
        c.id: c
        for c in await curriculum.record_courses(
            db, {s.course_id for s in section_rows.values()}
        )
    }
    course_marks: list[tuple[Decimal, str]] = []
    for item in active:
        mark = marks_by_enrollment.get(item.enrollment_id)
        section = section_rows.get(item.section_id)
        course = course_rows.get(section.course_id) if section is not None else None
        if mark is None or section is None or course is None:
            continue
        course_marks.append((course.total_units, mark))

    all_terms = _chronological_terms(await academics.list_all_terms(db))
    prior_term_ids = [
        t.id
        for t in all_terms
        if t.id != term_id
        and (
            (t.start_date, t.end_date, str(t.id))
            < (target_term.start_date, target_term.end_date, str(target_term.id))
        )
    ]
    prior_standing: str | None = None
    if prior_term_ids:
        prior_rows = await repository.list_standings_for_students_in_terms(
            db, [student_id], prior_term_ids
        )
        by_term_id = {row.academic_term_id: row for row in prior_rows}
        for prior_id in reversed(prior_term_ids):
            if prior_id in by_term_id:
                prior_standing = by_term_id[prior_id].standing
                break

    deficiency_pct = _compute_deficiency_pct(course_marks)
    tier = evaluate_standing_tier(deficiency_pct, prior_standing=prior_standing)
    return StandingComputationRead(
        student_id=student_id,
        academic_term_id=term_id,
        standing=tier,
        unit_reduction=unit_reduction_for(tier),
        deficiency_percentage=deficiency_pct,
        consequence=consequence_for(tier),
        prior_standing=prior_standing,
    )


@logged("academic_standing.recompute_standing")
async def recompute_standing(
    db: AsyncSession,
    term: uuid.UUID | object,
    *,
    computed_at: datetime | None = None,
) -> RecomputeStandingResult:
    """Recompute and store standing for every student enrolled in ``term``."""
    term_id = _resolve_uuid(term)
    target_term = await academics.get_term_by_id(db, term_id)
    if target_term is None:
        raise ResourceNotFoundError

    now = _utc(computed_at or datetime.now(UTC))
    enrollments = await enrollment.list_term_course_enrollments(db, term_id)
    if not enrollments:
        return RecomputeStandingResult(
            academic_term_id=term_id, processed=0, tier_changes=0
        )

    active_by_student: dict[uuid.UUID, list] = {}
    all_student_ids: set[uuid.UUID] = set()
    active_enrollment_ids: list[uuid.UUID] = []
    for item in enrollments:
        all_student_ids.add(item.student_id)
        if item.status.strip().lower() in ENROLLED_STATUSES:
            active_by_student.setdefault(item.student_id, []).append(item)
            active_enrollment_ids.append(item.enrollment_id)

    term_sections = {s.id: s for s in await sections.list_term_sections(db, term_id)}
    course_ids = {s.course_id for s in term_sections.values()}
    courses = {c.id: c for c in await curriculum.record_courses(db, course_ids)}
    marks_by_enrollment = await grading.list_published_marks_for_enrollments(
        db, active_enrollment_ids
    )

    all_terms = _chronological_terms(await academics.list_all_terms(db))
    prior_term_ids = [
        t.id
        for t in all_terms
        if t.id != term_id
        and (
            (t.start_date, t.end_date, str(t.id))
            < (target_term.start_date, target_term.end_date, str(target_term.id))
        )
    ]
    prior_by_student: dict[uuid.UUID, str] = {}
    if prior_term_ids:
        prior_rows = await repository.list_standings_for_students_in_terms(
            db, all_student_ids, prior_term_ids
        )
        prior_lookup = {
            (row.student_id, row.academic_term_id): row.standing for row in prior_rows
        }
        for student_id in all_student_ids:
            for prior_id in reversed(prior_term_ids):
                if (student_id, prior_id) in prior_lookup:
                    prior_by_student[student_id] = prior_lookup[(student_id, prior_id)]
                    break

    existing_by_student = {
        row.student_id: row
        for row in await repository.list_standings_for_term(db, term_id)
    }

    tier_changes = 0
    standings_by_student: dict[uuid.UUID, str] = {}

    for student_id in sorted(all_student_ids, key=str):
        student_items = active_by_student.get(student_id, [])
        course_marks: list[tuple[Decimal, str]] = []
        for item in student_items:
            mark = marks_by_enrollment.get(item.enrollment_id)
            section = term_sections.get(item.section_id)
            course = courses.get(section.course_id) if section is not None else None
            if mark is None or section is None or course is None:
                continue
            course_marks.append((course.total_units, mark))

        deficiency_pct = _compute_deficiency_pct(course_marks)
        prior_standing = prior_by_student.get(student_id)
        tier = evaluate_standing_tier(deficiency_pct, prior_standing=prior_standing)
        reduction = unit_reduction_for(tier)
        consequence = consequence_for(tier)
        standings_by_student[student_id] = tier.value

        existing = existing_by_student.get(student_id)
        if existing is None:
            record_id = uuid.uuid4()
            repository.stage_standing(
                db,
                id=record_id,
                student_id=student_id,
                academic_term_id=term_id,
                standing=tier.value,
                unit_reduction=reduction,
                deficiency_percentage=deficiency_pct,
                consequence=consequence,
                computed_at=now,
            )
            should_audit = prior_standing is None or prior_standing != tier.value
            old_tier = prior_standing
        else:
            record_id = existing.id
            old_tier = existing.standing
            should_audit = old_tier != tier.value
            if (
                existing.standing != tier.value
                or existing.unit_reduction != reduction
                or Decimal(str(existing.deficiency_percentage)) != deficiency_pct
                or existing.consequence != consequence
            ):
                existing.standing = tier.value
                existing.unit_reduction = reduction
                existing.deficiency_percentage = deficiency_pct
                existing.consequence = consequence
                existing.computed_at = now

        if should_audit:
            tier_changes += 1
            audit.stage(
                db,
                action=STANDING_TIER_CHANGED_ACTION,
                actor_id=None,
                target_type="academic_standing",
                target_id=record_id,
                occurred_at=now,
                prior_state={"tier": old_tier},
                new_state={
                    "tier": tier.value,
                    "deficiencyPercentage": str(deficiency_pct),
                    "computedAt": now.isoformat(),
                },
                payload={
                    "actor": "system",
                    "studentId": str(student_id),
                    "academicTermId": str(term_id),
                    "oldTier": old_tier,
                    "newTier": tier.value,
                    "computationDate": now.isoformat(),
                    "deficiencyPercentage": str(deficiency_pct),
                },
            )
            if tier != StandingTier.GOOD:
                # No marks or percentages: the email names the tier and what
                # it means, and the details stay behind sign-in.
                publish_transactional(
                    db,
                    Event(
                        name=STANDING_EVALUATED_EVENT,
                        payload={
                            "user_id": str(student_id),
                            "standing_id": str(record_id),
                            "academic_term_id": str(term_id),
                            "term": term_label(
                                target_term.academic_year, target_term.semester
                            ),
                            "standing": tier.value,
                            "unit_reduction": reduction,
                            "consequence": consequence,
                            "appealable": tier.value in APPEALABLE_STANDING_TIERS,
                        },
                    ),
                )

    await grading.sync_term_standings(
        db,
        term_id=term_id,
        standings_by_student=standings_by_student,
        calculated_at=now,
    )
    await db.commit()
    return RecomputeStandingResult(
        academic_term_id=term_id,
        processed=len(all_student_ids),
        tier_changes=tier_changes,
    )


async def _latest_stored_standing(db: AsyncSession, student_id: uuid.UUID):
    rows = await repository.list_student_standings(db, student_id)
    if not rows:
        return None
    if len(rows) == 1:
        return rows[0]
    terms = {
        t.id: t
        for t in await academics.record_terms(
            db, {row.academic_term_id for row in rows}
        )
    }
    return max(
        rows,
        key=lambda row: (
            terms[row.academic_term_id].end_date
            if row.academic_term_id in terms
            else _utc(row.computed_at).date(),
            _utc(row.computed_at),
            str(row.id),
        ),
    )


@dataclass(frozen=True, slots=True)
class _EffectiveStanding:
    standing: str
    unit_reduction: int
    consequence: str
    appeal_available: bool


async def _effective_standing(
    db: AsyncSession, row: AcademicStandingRecord
) -> _EffectiveStanding:
    """Apply appeal state to a stored standing row.

    A pending or denied appeal lifts nothing. Once the Dean grants the appeal
    for the row's term, its unit reduction and enrollment block stop applying,
    so it reads as Good Standing. An appeal can be filed only for a restricting
    tier that has no open appeal for that term.
    """
    if row.standing in APPEALABLE_STANDING_TIERS:
        granted = await repository.get_granted_appeal(
            db, row.student_id, row.academic_term_id
        )
        if granted is not None:
            return _EffectiveStanding(
                standing=StandingTier.GOOD.value,
                unit_reduction=0,
                consequence=STANDING_APPEAL_GRANTED_CONSEQUENCE,
                appeal_available=False,
            )
        open_appeal = await repository.get_open_appeal(
            db, row.student_id, row.academic_term_id
        )
        appeal_available = open_appeal is None
    else:
        appeal_available = False
    return _EffectiveStanding(
        standing=row.standing,
        unit_reduction=row.unit_reduction,
        consequence=row.consequence,
        appeal_available=appeal_available,
    )


@logged("academic_standing.get_student_standing", fields=("student_id",))
async def get_student_standing(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    target_student_id: uuid.UUID | None = None,
) -> StandingRead:
    """Return the signed-in student's stored standing without recomputing."""
    if target_student_id is not None and target_student_id != student_id:
        raise ResourceNotFoundError
    row = await _latest_stored_standing(db, student_id)
    if row is None:
        return StandingRead(
            standing=StandingTier.GOOD.value,
            unit_reduction=0,
            deficiency_percentage=None,
            computed_at=None,
            consequence=consequence_for(StandingTier.GOOD),
            appeal_available=False,
            academic_term_id=None,
            term=None,
        )
    effective = await _effective_standing(db, row)
    term = await academics.get_term_by_id(db, row.academic_term_id)
    term_label = f"{term.academic_year}-{term.semester}" if term is not None else None
    return StandingRead(
        standing=effective.standing,
        unit_reduction=effective.unit_reduction,
        deficiency_percentage=_quantize_pct(Decimal(str(row.deficiency_percentage))),
        computed_at=_utc(row.computed_at),
        consequence=effective.consequence,
        appeal_available=effective.appeal_available,
        academic_term_id=row.academic_term_id,
        term=term_label,
    )


async def get_student_scholastic_standing(
    db: AsyncSession, student_id: uuid.UUID
) -> ScholasticStandingRead:
    """Return stored standing for enrollment checks, falling back to grading cache.

    The granted-appeal override and appeal availability come from
    ``_effective_standing``, the same as ``GET /student/standing``.
    """
    row = await _latest_stored_standing(db, student_id)
    if row is None:
        return await grading.get_student_scholastic_standing(db, student_id)
    effective = await _effective_standing(db, row)
    return ScholasticStandingRead(
        value=effective.standing,
        unit_reduction=effective.unit_reduction,
        explanation=effective.consequence,
        appeal_available=effective.appeal_available,
    )


async def _resolve_term_input(
    db: AsyncSession, raw_term: uuid.UUID | str
) -> AcademicTermRead:
    if isinstance(raw_term, uuid.UUID):
        term = await academics.get_term_by_id(db, raw_term)
        if term is None:
            raise ResourceNotFoundError
        return term
    cleaned = raw_term.strip()
    if not cleaned:
        raise StandingAppealValidationError("Term is required.")
    try:
        term_uuid = uuid.UUID(cleaned)
    except ValueError:
        term_uuid = None
    if term_uuid is not None:
        term = await academics.get_term_by_id(db, term_uuid)
        if term is None:
            raise ResourceNotFoundError
        return term

    normalized = cleaned.casefold()
    for term in await academics.list_all_terms(db):
        candidates = {
            f"{term.academic_year}-{term.semester}".casefold(),
            f"{term.academic_year} {term.semester}".casefold(),
            f"{term.academic_year}/{term.semester}".casefold(),
        }
        if normalized in candidates:
            return term
    raise ResourceNotFoundError


async def _build_appeal_reads(
    db: AsyncSession, appeals: list
) -> list[StandingAppealRead]:
    if not appeals:
        return []
    student_ids = {row.student_id for row in appeals}
    term_ids = {row.academic_term_id for row in appeals}
    identities = await users.overload_student_identities(db, student_ids)
    program_ids = {identity.program_id for identity in identities.values()}
    programs = await curriculum.programs_by_ids(db, program_ids)
    terms = {t.id: t for t in await academics.record_terms(db, term_ids)}

    reads: list[StandingAppealRead] = []
    for row in appeals:
        identity = identities.get(row.student_id)
        program = programs.get(identity.program_id) if identity is not None else None
        term = terms.get(row.academic_term_id)
        term_label = (
            f"{term.academic_year}-{term.semester}"
            if term is not None
            else str(row.academic_term_id)
        )
        reads.append(
            StandingAppealRead(
                appeal_id=row.id,
                student_id=row.student_id,
                academic_term_id=row.academic_term_id,
                term=term_label,
                current_standing=row.current_standing,
                reason=row.details or row.appeal_reason,
                state=row.status,  # type: ignore[arg-type]
                remarks=row.review_notes,
                reviewed_by=row.reviewed_by,
                resolved_at=_utc(row.resolved_at) if row.resolved_at else None,
                created_at=_utc(row.created_at),
                student_number=identity.student_number if identity else None,
                student_name=identity.full_name if identity else None,
                program_code=program.code if program else None,
                department=program.department if program else None,
                college=program.college if program else None,
            )
        )
    return reads


def _appeal_in_scope(
    appeal: StandingAppealRead,
    *,
    position: str,
    department: str | None,
    college: str | None,
) -> bool:
    if position == "registrar":
        return True
    if position == "chairperson":
        return department is not None and appeal.department == department
    if position == "dean":
        return college is not None and appeal.college == college
    return False


@logged("academic_standing.file_appeal", fields=("student_id",))
async def file_appeal(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    payload: CreateStandingAppealRequest,
    client_ip: str | None = None,
) -> StandingAppealRead:
    """File a student standing appeal for a non-Good Standing term evaluation."""
    reason = payload.reason.strip()
    if not reason:
        raise StandingAppealValidationError("Appeal reason must not be blank.")
    details = payload.details.strip() if payload.details else reason

    term = await _resolve_term_input(db, payload.term)
    stored = await repository.get_standing_for_term(db, student_id, term.id)
    if stored is None:
        # Fall back to legacy grading cache if a term was only seeded there.
        legacy = await grading.get_student_scholastic_standing(db, student_id)
        current_standing = legacy.value if legacy.value else StandingTier.GOOD.value
    else:
        current_standing = stored.standing

    if current_standing not in APPEALABLE_STANDING_TIERS:
        raise StandingAppealNotAllowedError

    existing_open = await repository.get_open_appeal(db, student_id, term.id)
    if existing_open is not None:
        raise StandingAppealAlreadyOpenError

    now = datetime.now(UTC)
    row = repository.add_appeal(
        db,
        student_id=student_id,
        academic_term_id=term.id,
        current_standing=current_standing,
        appeal_reason=reason[:100],
        details=details,
        supporting_doc_url=payload.supporting_doc_url,
        status=APPEAL_STATE_PENDING,
        created_at=now,
    )
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise StandingAppealAlreadyOpenError from None

    audit.stage(
        db,
        action=STANDING_APPEAL_FILED_ACTION,
        actor_id=student_id,
        target_type="academic_standing_appeal",
        target_id=row.id,
        occurred_at=now,
        prior_state=None,
        new_state={
            "state": APPEAL_STATE_PENDING,
            "currentStanding": current_standing,
            "academicTermId": str(term.id),
        },
        payload={
            "role": "student",
            "timestamp": now.isoformat(),
            "ip_address": client_ip,
        },
    )
    await db.commit()
    refreshed = await repository.get_appeal(db, row.id)
    if refreshed is None:
        raise ResourceNotFoundError
    [result] = await _build_appeal_reads(db, [refreshed])
    return result


@logged("academic_standing.list_student_appeals", fields=("student_id",))
async def list_student_appeals(
    db: AsyncSession, *, student_id: uuid.UUID
) -> list[StandingAppealRead]:
    """List standing appeals belonging to the signed-in student."""
    rows = await repository.list_student_appeals(db, student_id)
    return await _build_appeal_reads(db, rows)


@logged("academic_standing.get_student_appeal", fields=("student_id", "appeal_id"))
async def get_student_appeal(
    db: AsyncSession, *, student_id: uuid.UUID, appeal_id: uuid.UUID
) -> StandingAppealRead:
    """Return one standing appeal owned by ``student_id``, or 404."""
    row = await repository.get_appeal(db, appeal_id)
    if row is None or row.student_id != student_id:
        raise ResourceNotFoundError
    [result] = await _build_appeal_reads(db, [row])
    return result


@logged("academic_standing.list_admin_appeals")
async def list_admin_appeals(
    db: AsyncSession,
    *,
    position: str,
    department: str | None,
    college: str | None,
) -> list[StandingAppealRead]:
    """List standing appeals filtered to the Admin position's scope."""
    if position not in {"chairperson", "dean", "registrar"}:
        raise ForbiddenError("This Admin position cannot review standing appeals.")
    rows = await repository.list_all_appeals(db)
    reads = await _build_appeal_reads(db, rows)
    return [
        item
        for item in reads
        if _appeal_in_scope(
            item, position=position, department=department, college=college
        )
    ]


@logged("academic_standing.get_admin_appeal", fields=("appeal_id",))
async def get_admin_appeal(
    db: AsyncSession,
    *,
    appeal_id: uuid.UUID,
    position: str,
    department: str | None,
    college: str | None,
) -> StandingAppealRead:
    """Return one in-scope standing appeal for Admin review, or 404."""
    if position not in {"chairperson", "dean", "registrar"}:
        raise ForbiddenError("This Admin position cannot review standing appeals.")
    row = await repository.get_appeal(db, appeal_id)
    if row is None:
        raise ResourceNotFoundError
    reads = await _build_appeal_reads(db, [row])
    if not reads or not _appeal_in_scope(
        reads[0], position=position, department=department, college=college
    ):
        raise ResourceNotFoundError
    return reads[0]


@logged("academic_standing.decide_appeal", fields=("appeal_id", "reviewer_id"))
async def decide_appeal(
    db: AsyncSession,
    *,
    appeal_id: uuid.UUID,
    decision: str,
    remarks: str | None,
    reviewer_id: uuid.UUID,
    position: str,
    department: str | None,
    college: str | None,
    client_ip: str | None = None,
) -> StandingAppealRead:
    """Record a College Dean's grant/deny decision on an in-scope appeal."""
    if position != "dean":
        raise ForbiddenError("Only a College Dean may decide a standing appeal.")

    row = await repository.get_appeal(db, appeal_id, lock=True)
    if row is None:
        raise ResourceNotFoundError

    reads = await _build_appeal_reads(db, [row])
    if not reads or not _appeal_in_scope(
        reads[0], position=position, department=department, college=college
    ):
        raise ResourceNotFoundError

    if row.status != APPEAL_STATE_PENDING:
        raise StandingAppealAlreadyDecidedError

    normalized_remarks = remarks.strip() if remarks is not None else None
    if not normalized_remarks:
        raise StandingDecisionRemarksRequiredError

    new_state = APPEAL_STATE_GRANTED if decision == "GRANT" else APPEAL_STATE_DENIED
    now = datetime.now(UTC)
    prior_state = {
        "state": row.status,
        "reviewedBy": str(row.reviewed_by) if row.reviewed_by else None,
        "remarks": row.review_notes,
    }
    row.status = new_state
    row.reviewed_by = reviewer_id
    row.review_notes = normalized_remarks
    row.resolved_at = now

    audit.stage(
        db,
        action=STANDING_APPEAL_DECIDED_ACTION,
        actor_id=reviewer_id,
        target_type="academic_standing_appeal",
        target_id=row.id,
        occurred_at=now,
        prior_state=prior_state,
        new_state={
            "state": new_state,
            "reviewedBy": str(reviewer_id),
            "remarks": normalized_remarks,
        },
        payload={
            "role": position,
            "position": position,
            "decision": decision,
            "remarks": normalized_remarks,
            "timestamp": now.isoformat(),
            "ip_address": client_ip,
        },
    )
    publish_transactional(
        db,
        Event(
            name=STANDING_APPEAL_DECIDED_EVENT,
            payload={
                "user_id": str(row.student_id),
                "appeal_id": str(row.id),
                "academic_term_id": str(row.academic_term_id),
                "state": new_state,
                "decision": decision,
                "remarks": normalized_remarks,
            },
        ),
    )
    await db.commit()
    refreshed = await repository.get_appeal(db, row.id)
    if refreshed is None:
        raise ResourceNotFoundError
    [result] = await _build_appeal_reads(db, [refreshed])
    return result


async def standing_report_counts(
    db: AsyncSession,
    *,
    term_id: uuid.UUID,
    program_code: str | None = None,
    department: str | None = None,
    college: str | None = None,
) -> list[tuple[str, str, int, str, int]]:
    """Stored standing counts per program, year level, and tier (US-RPT-002)."""
    return await repository.standing_report_counts(
        db,
        term_id=term_id,
        program_code=program_code,
        department=department,
        college=college,
    )
