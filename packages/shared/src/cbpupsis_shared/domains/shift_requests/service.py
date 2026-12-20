"""Business rules and transactional workflow for student shift requests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core import logged
from cbpupsis_core.events import Event
from cbpupsis_core.exceptions import ValidationError
from cbpupsis_shared.domains.academics import client as academics_client
from cbpupsis_shared.domains.audit import client as audit_client
from cbpupsis_shared.domains.auth.exceptions import (
    InsufficientRoleError,
    ResourceNotFoundError,
)
from cbpupsis_shared.domains.billing import client as billing_client
from cbpupsis_shared.domains.curriculum import client as curriculum_client
from cbpupsis_shared.domains.curriculum.schemas import ProgramRead
from cbpupsis_shared.domains.shift_requests import repository
from cbpupsis_shared.domains.shift_requests.constants import (
    DECISION_ACCEPT,
    DECISION_APPLY,
    DECISION_REJECT,
    DECISION_RELEASE,
    SHIFT_REQUEST_ACCEPTED_ACTION,
    SHIFT_REQUEST_APPLIED_ACTION,
    SHIFT_REQUEST_DECIDED_EVENT,
    SHIFT_REQUEST_FILED_ACTION,
    SHIFT_REQUEST_REJECTED_ACTION,
    SHIFT_REQUEST_RELEASED_ACTION,
    STATE_APPLIED,
    STATE_PENDING_ACCEPTANCE,
    STATE_PENDING_REGISTRAR,
    STATE_PENDING_RELEASE,
    STATE_REJECTED,
    TERMINAL_STATES,
)
from cbpupsis_shared.domains.shift_requests.exceptions import (
    ApprovalOutOfOrderError,
    DecisionRemarksRequiredError,
    RequestAlreadyDecidedError,
    ShiftHoldOpenError,
    ShiftRequestAlreadyOpenError,
    ShiftTargetCurriculumMissingError,
)
from cbpupsis_shared.domains.shift_requests.schemas import (
    ShiftRequestCreate,
    ShiftRequestDecision,
    ShiftRequestRead,
    ShiftTargetProgramRead,
)
from cbpupsis_shared.domains.users import client as users_client
from cbpupsis_shared.outbox import publish_transactional


def _admission_year_from_student_number(student_number: str) -> int | None:
    prefix = student_number.strip()[:4]
    return int(prefix) if len(prefix) == 4 and prefix.isdigit() else None


def _latest_remarks(row) -> str | None:
    if row.state == STATE_REJECTED:
        return row.rejection_remarks
    if row.state == STATE_APPLIED:
        return row.apply_remarks
    if row.state == STATE_PENDING_REGISTRAR:
        return row.acceptance_remarks
    if row.state == STATE_PENDING_ACCEPTANCE:
        return row.release_remarks
    return None


async def _hydrate(db: AsyncSession, rows: list) -> list[ShiftRequestRead]:
    if not rows:
        return []
    student_ids = {row.student_id for row in rows}
    program_ids = {
        pid for row in rows for pid in (row.current_program_id, row.target_program_id)
    }
    identities = await users_client.overload_student_identities(db, student_ids)
    programs = await curriculum_client.programs_by_ids(db, program_ids)

    items: list[ShiftRequestRead] = []
    for row in rows:
        identity = identities.get(row.student_id)
        current_prog: ProgramRead | None = programs.get(row.current_program_id)
        target_prog: ProgramRead | None = programs.get(row.target_program_id)
        items.append(
            ShiftRequestRead(
                id=row.id,
                request_id=row.id,
                student_id=row.student_id,
                student_number=identity.student_number if identity else None,
                student_name=identity.full_name if identity else None,
                current_program_id=row.current_program_id,
                current_program_code=current_prog.code if current_prog else None,
                current_program_name=current_prog.name if current_prog else None,
                current_department=current_prog.department if current_prog else None,
                current_college=current_prog.college if current_prog else None,
                target_program_id=row.target_program_id,
                target_program_code=target_prog.code if target_prog else None,
                target_program_name=target_prog.name if target_prog else None,
                target_department=target_prog.department if target_prog else None,
                target_college=target_prog.college if target_prog else None,
                previous_curriculum_id=row.previous_curriculum_id,
                target_curriculum_id=row.target_curriculum_id,
                effective_term_id=row.effective_term_id,
                reason=row.reason,
                state=row.state,
                remarks=_latest_remarks(row),
                released_by=row.released_by,
                released_at=row.released_at,
                release_remarks=row.release_remarks,
                accepted_by=row.accepted_by,
                accepted_at=row.accepted_at,
                acceptance_remarks=row.acceptance_remarks,
                applied_by=row.applied_by,
                applied_at=row.applied_at,
                apply_remarks=row.apply_remarks,
                rejected_by=row.rejected_by,
                rejected_at=row.rejected_at,
                rejected_step=row.rejected_step,
                rejection_remarks=row.rejection_remarks,
                version=row.version,
                created_at=row.created_at,
                updated_at=row.updated_at,
            )
        )
    return items


@logged("shift_requests.list_target_programs", fields=("student_id",))
async def list_shift_target_programs(
    db: AsyncSession, *, student_id: uuid.UUID
) -> list[ShiftTargetProgramRead]:
    """List the programs ``student_id`` may file a shift request into.

    The same rule filing applies: the target must be an active program other
    than the student's current one. Filing does not require another college,
    so programs in the student's own college are listed too. Ordered by code.
    """
    profile = await users_client.get_student_profile(db, student_id)
    if profile is None:
        raise ResourceNotFoundError
    programs = await curriculum_client.list_active_programs(db)
    return [
        ShiftTargetProgramRead(
            id=program.id,
            code=program.code,
            name=program.name,
            department=program.department,
            college=program.college,
        )
        for program in programs
        if program.id != profile.program_id
    ]


@logged("shift_requests.file", fields=("student_id",))
async def file_shift_request(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    payload: ShiftRequestCreate,
    client_ip: str | None = None,
) -> ShiftRequestRead:
    """File a student shift request in ``PENDING_RELEASE``."""
    try:
        if await users_client.lock_active_user(db, student_id) is None:
            raise ResourceNotFoundError
        profile = await users_client.get_student_profile(db, student_id)
        if profile is None:
            raise ResourceNotFoundError

        holds = await billing_client.get_student_holds(
            db,
            student_id=student_id,
            has_financial_hold=profile.has_financial_hold,
            has_academic_hold=profile.has_academic_hold,
        )
        if holds:
            raise ShiftHoldOpenError(
                [
                    {
                        "type": hold.type,
                        "office": hold.office,
                        "description": hold.description,
                        "amountOutstanding": hold.amount_outstanding,
                        "currency": hold.currency,
                    }
                    for hold in holds
                ]
            )

        open_request = await repository.get_open_shift_request_for_student(
            db, student_id
        )
        if open_request is not None:
            raise ShiftRequestAlreadyOpenError(
                request_id=open_request.id,
                state=open_request.state,
            )

        reason = payload.reason.strip()
        if not reason:
            raise ValidationError(
                "Reason is required when filing a shift request.",
                code="VALIDATION_ERROR",
            )

        target_code = payload.target_program_code.strip().upper()
        programs = await curriculum_client.active_programs_by_code(db, [target_code])
        target_program = programs.get(target_code)
        if target_program is None:
            raise ResourceNotFoundError

        if target_program.id == profile.program_id:
            raise ValidationError(
                "You are already enrolled in the selected target program.",
                code="VALIDATION_ERROR",
            )

        row = repository.add_shift_request(
            db,
            student_id=student_id,
            current_program_id=profile.program_id,
            target_program_id=target_program.id,
            previous_curriculum_id=profile.curriculum_id,
            reason=reason,
        )
        try:
            await db.flush()
        except IntegrityError as exc:
            await db.rollback()
            existing = await repository.get_open_shift_request_for_student(
                db, student_id
            )
            if existing is not None:
                raise ShiftRequestAlreadyOpenError(
                    request_id=existing.id,
                    state=existing.state,
                ) from exc
            raise

        audit_client.stage(
            db,
            action=SHIFT_REQUEST_FILED_ACTION,
            actor_id=student_id,
            target_type="shift_request",
            target_id=row.id,
            prior_state=None,
            new_state={
                "state": row.state,
                "currentProgramId": str(row.current_program_id),
                "targetProgramId": str(row.target_program_id),
            },
            payload={"role": "student", "ip_address": client_ip},
        )
        await db.commit()
        await db.refresh(row)
        return (await _hydrate(db, [row]))[0]
    except Exception:
        await db.rollback()
        raise


@logged("shift_requests.get_for_student", fields=("student_id",))
async def get_student_shift_request(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    request_id: uuid.UUID,
) -> ShiftRequestRead:
    """Return one shift request owned by ``student_id``, or raise 404."""
    row = await repository.get_shift_request(db, request_id)
    if row is None or row.student_id != student_id:
        raise ResourceNotFoundError
    return (await _hydrate(db, [row]))[0]


@logged("shift_requests.list_for_student", fields=("student_id",))
async def list_student_shift_requests(
    db: AsyncSession, *, student_id: uuid.UUID
) -> list[ShiftRequestRead]:
    """List shift requests owned by the signed-in student."""
    rows = await repository.list_student_shift_requests(db, student_id)
    return await _hydrate(db, rows)


async def _scoped_program_ids(
    db: AsyncSession,
    *,
    position: str,
    department_id: str | None,
    college_id: str | None,
) -> list[uuid.UUID] | None:
    if position == "registrar":
        return None
    if position == "dean":
        if not college_id:
            return []
        return await curriculum_client.program_ids_in_scope(db, college=college_id)
    if position in {"chairperson", "chair"}:
        if not department_id:
            return []
        return await curriculum_client.program_ids_in_scope(
            db, department=department_id
        )
    raise InsufficientRoleError


@logged("shift_requests.list_for_admin")
async def list_admin_shift_requests(
    db: AsyncSession,
    *,
    position: str,
    department_id: str | None,
    college_id: str | None,
) -> list[ShiftRequestRead]:
    """List shift requests visible to the caller's Admin role and scope."""
    program_ids = await _scoped_program_ids(
        db,
        position=position,
        department_id=department_id,
        college_id=college_id,
    )
    rows = await repository.list_shift_requests(db, program_ids=program_ids)
    return await _hydrate(db, rows)


def _step_action(decision: str) -> str:
    return {
        DECISION_RELEASE: SHIFT_REQUEST_RELEASED_ACTION,
        DECISION_ACCEPT: SHIFT_REQUEST_ACCEPTED_ACTION,
        DECISION_APPLY: SHIFT_REQUEST_APPLIED_ACTION,
        DECISION_REJECT: SHIFT_REQUEST_REJECTED_ACTION,
    }[decision]


@logged("shift_requests.decide", fields=("actor_id",))
async def decide_shift_request(
    db: AsyncSession,
    *,
    request_id: uuid.UUID,
    actor_id: uuid.UUID,
    position: str,
    department_id: str | None,
    college_id: str | None,
    payload: ShiftRequestDecision,
    client_ip: str | None = None,
) -> ShiftRequestRead:
    """Validate role/scope/step and record one shift request decision."""
    _ = department_id
    try:
        if position not in {"dean", "registrar"}:
            raise InsufficientRoleError

        row = await repository.get_shift_request(db, request_id, for_update=True)
        if row is None:
            raise ResourceNotFoundError

        programs = await curriculum_client.programs_by_ids(
            db, {row.current_program_id, row.target_program_id}
        )
        current_program = programs.get(row.current_program_id)
        target_program = programs.get(row.target_program_id)
        if current_program is None or target_program is None:
            raise ResourceNotFoundError

        if position == "dean":
            in_college_scope = college_id is not None and college_id in {
                current_program.college,
                target_program.college,
            }
            if not in_college_scope:
                raise ResourceNotFoundError

        decision = payload.decision
        if position == "registrar" and decision in {
            DECISION_RELEASE,
            DECISION_ACCEPT,
        }:
            raise InsufficientRoleError
        if position == "dean" and decision == DECISION_APPLY:
            raise InsufficientRoleError

        if row.state in TERMINAL_STATES:
            raise RequestAlreadyDecidedError

        prior_state = row.state
        if prior_state == STATE_PENDING_RELEASE:
            if (
                position != "dean"
                or college_id != current_program.college
                or decision not in {DECISION_RELEASE, DECISION_REJECT}
            ):
                raise ApprovalOutOfOrderError
        elif prior_state == STATE_PENDING_ACCEPTANCE:
            if (
                position != "dean"
                or college_id != target_program.college
                or decision not in {DECISION_ACCEPT, DECISION_REJECT}
            ):
                raise ApprovalOutOfOrderError
        elif prior_state == STATE_PENDING_REGISTRAR:
            if position != "registrar" or decision not in {
                DECISION_APPLY,
                DECISION_REJECT,
            }:
                raise ApprovalOutOfOrderError
        else:
            raise ApprovalOutOfOrderError

        remarks = (payload.remarks or "").strip()
        if decision == DECISION_REJECT and not remarks:
            raise DecisionRemarksRequiredError

        now = datetime.now(UTC)
        audit_prior: dict[str, object] = {"state": prior_state}
        audit_new: dict[str, object] = {}

        if decision == DECISION_RELEASE:
            row.state = STATE_PENDING_ACCEPTANCE
            row.released_by = actor_id
            row.released_at = now
            row.release_remarks = remarks or None
            audit_new = {"state": row.state}
        elif decision == DECISION_ACCEPT:
            row.state = STATE_PENDING_REGISTRAR
            row.accepted_by = actor_id
            row.accepted_at = now
            row.acceptance_remarks = remarks or None
            audit_new = {"state": row.state}
        elif decision == DECISION_REJECT:
            row.state = STATE_REJECTED
            row.rejected_by = actor_id
            row.rejected_at = now
            row.rejected_step = prior_state
            row.rejection_remarks = remarks
            audit_new = {"state": row.state, "rejectedStep": prior_state}
        else:
            # APPLY: atomically update the student's program and curriculum version.
            student_profile = await users_client.get_student_profile(db, row.student_id)
            if student_profile is None:
                raise ResourceNotFoundError
            admission_year = _admission_year_from_student_number(
                student_profile.student_number
            )
            target_curriculum = await curriculum_client.resolve_curriculum_for_program(
                db,
                program_id=target_program.id,
                admission_year=admission_year,
            )
            if target_curriculum is None:
                # Applying anyway would leave the student with no curriculum,
                # and so with no prescribed load and no courses to enroll in.
                raise ShiftTargetCurriculumMissingError(target_program.code)
            previous_curriculum = (
                await curriculum_client.get_curriculum(
                    db, student_profile.curriculum_id
                )
                if student_profile.curriculum_id is not None
                else None
            )
            next_term = await academics_client.get_next_term(db)

            new_curriculum_id = target_curriculum.id
            (
                old_program_id,
                old_curriculum_id,
                _updated_profile,
            ) = await users_client.stage_update_student_program(
                db,
                row.student_id,
                program_id=target_program.id,
                curriculum_id=new_curriculum_id,
            )

            row.state = STATE_APPLIED
            row.target_curriculum_id = new_curriculum_id
            row.effective_term_id = next_term.id if next_term else None
            row.applied_by = actor_id
            row.applied_at = now
            row.apply_remarks = remarks or None

            audit_prior = {
                "state": prior_state,
                "studentId": str(row.student_id),
                "programId": str(old_program_id),
                "programCode": current_program.code,
                "curriculumId": str(old_curriculum_id) if old_curriculum_id else None,
                "curriculumYear": (
                    previous_curriculum.curriculum_year if previous_curriculum else None
                ),
            }
            audit_new = {
                "state": row.state,
                "studentId": str(row.student_id),
                "programId": str(target_program.id),
                "programCode": target_program.code,
                "curriculumId": str(new_curriculum_id),
                "curriculumYear": target_curriculum.curriculum_year,
                "effectiveTermId": (
                    str(row.effective_term_id) if row.effective_term_id else None
                ),
            }

        row.version += 1
        row.updated_at = now

        audit_client.stage(
            db,
            action=_step_action(decision),
            actor_id=actor_id,
            target_type="shift_request",
            target_id=row.id,
            occurred_at=now,
            prior_state=audit_prior,
            new_state=audit_new,
            payload={
                "role": "admin",
                "position": position,
                "decision": decision,
                "step": prior_state,
                "remarks": remarks or None,
                "ip_address": client_ip,
            },
        )
        publish_transactional(
            db,
            Event(
                name=SHIFT_REQUEST_DECIDED_EVENT,
                payload={
                    "user_id": str(row.student_id),
                    "request_id": str(row.id),
                    "step": prior_state,
                    "decision": decision,
                    "state": row.state,
                    "remarks": remarks or None,
                    "target_program_code": target_program.code,
                },
            ),
        )
        await db.flush()
        await db.commit()
        await db.refresh(row)
        return (await _hydrate(db, [row]))[0]
    except Exception:
        await db.rollback()
        raise
