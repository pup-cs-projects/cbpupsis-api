"""Business rules for student records requests and Registrar clearance (US-FORM-005)."""

from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import uuid
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_core import logged
from cbpupsis_database.models.records_requests import RecordsRequest
from cbpupsis_shared.domains.audit import client as audit
from cbpupsis_shared.domains.auth.exceptions import (
    InsufficientRoleError,
    ResourceNotFoundError,
)
from cbpupsis_shared.domains.billing import client as billing
from cbpupsis_shared.domains.curriculum import client as curriculum
from cbpupsis_shared.domains.grading import client as grading
from cbpupsis_shared.domains.records_requests import exports, repository
from cbpupsis_shared.domains.records_requests.constants import (
    AUDIT_ACTION_ISSUED,
    AUDIT_ACTION_REJECTED,
    DECISION_REJECT,
    STATE_ISSUED,
    STATE_PENDING_CLEARANCE,
    STATE_REJECTED,
    TYPE_TRANSCRIPT,
)
from cbpupsis_shared.domains.records_requests.exceptions import (
    RecordsClearanceIncompleteError,
    RecordsDecisionRemarksRequiredError,
    RecordsDocumentNotIssuedError,
    RecordsDocumentUnavailableError,
    RecordsRequestAlreadyDecidedError,
)
from cbpupsis_shared.domains.records_requests.schemas import (
    AdminRecordsRequestRead,
    RecordsRequestRead,
    RecordsVerificationRead,
)
from cbpupsis_shared.domains.users import client as users

_CODE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,64}\Z")
_PDF_SLOTS = asyncio.Semaphore(2)


def _utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt


def _utc_opt(dt: datetime | None) -> datetime | None:
    return None if dt is None else _utc(dt)


def _hash_code(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def _to_student_read(row: RecordsRequest) -> RecordsRequestRead:
    return RecordsRequestRead(
        request_id=row.id,
        student_id=row.student_id,
        type=row.request_type,  # type: ignore[arg-type]
        purpose=row.purpose,
        state=row.state,  # type: ignore[arg-type]
        remarks=row.remarks,
        verification_code=row.verification_code if row.state == STATE_ISSUED else None,
        issued_at=_utc_opt(row.issued_at),
        decided_at=_utc_opt(row.decided_at),
        created_at=_utc(row.created_at),
    )


async def _to_admin_reads(
    db: AsyncSession, rows: list[RecordsRequest]
) -> list[AdminRecordsRequestRead]:
    if not rows:
        return []
    student_ids = {row.student_id for row in rows}
    identities = await users.overload_student_identities(db, student_ids)
    program_ids = {ident.program_id for ident in identities.values()}
    programs = await curriculum.programs_by_ids(db, program_ids) if program_ids else {}
    items: list[AdminRecordsRequestRead] = []
    for row in rows:
        ident = identities.get(row.student_id)
        program = programs.get(ident.program_id) if ident else None
        items.append(
            AdminRecordsRequestRead(
                request_id=row.id,
                student_id=row.student_id,
                student_number=ident.student_number if ident else "",
                student_name=ident.full_name if ident else "",
                program_code=program.code if program else "",
                department=program.department if program else "",
                college=program.college if program else None,
                type=row.request_type,  # type: ignore[arg-type]
                purpose=row.purpose,
                state=row.state,  # type: ignore[arg-type]
                remarks=row.remarks,
                verification_code=(
                    row.verification_code if row.state == STATE_ISSUED else None
                ),
                issued_at=_utc_opt(row.issued_at),
                decided_at=_utc_opt(row.decided_at),
                decided_by=row.decided_by,
                created_at=_utc(row.created_at),
            )
        )
    return items


async def _render_document(
    db: AsyncSession,
    *,
    row: RecordsRequest,
    program_name: str,
    issued_at: datetime,
    verification_code: str,
) -> bytes:
    if row.request_type == TYPE_TRANSCRIPT:
        transcript = await grading.read_transcript(
            db, student_id=row.student_id, complete=True
        )
        renderer = exports.render_official_transcript_pdf
        kwargs = {
            "record": transcript,
            "program_name": program_name,
            "purpose": row.purpose,
            "issued_at": issued_at,
            "verification_code": verification_code,
        }
    else:
        identity = await users.schedule_identity(db, row.student_id)
        if identity is None:
            raise ResourceNotFoundError
        renderer = exports.render_honorable_dismissal_pdf
        kwargs = {
            "student_name": identity.full_name,
            "student_number": identity.student_number,
            "program_name": program_name,
            "purpose": row.purpose,
            "issued_at": issued_at,
            "verification_code": verification_code,
        }

    async with _PDF_SLOTS:
        try:
            async with asyncio.timeout(5):
                pdf_bytes = await asyncio.to_thread(renderer, **kwargs)
        except Exception as exc:
            raise RecordsDocumentUnavailableError from exc
    if not pdf_bytes.startswith(b"%PDF-"):
        raise RecordsDocumentUnavailableError
    return pdf_bytes


@logged("records_requests.create", fields=("student_id",))
async def create_request(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    request_type: str,
    purpose: str,
) -> RecordsRequestRead:
    """File a new transcript or honorable dismissal request in PENDING_CLEARANCE."""
    profile = await users.get_student_profile(db, student_id)
    if profile is None:
        raise ResourceNotFoundError
    row = repository.stage_create(
        db,
        student_id=student_id,
        request_type=request_type,
        purpose=purpose,
    )
    await db.commit()
    await db.refresh(row)
    return _to_student_read(row)


@logged("records_requests.list_student", fields=("student_id",))
async def list_student_requests(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
) -> list[RecordsRequestRead]:
    """List records requests owned by the authenticated student."""
    rows = await repository.list_by_student(db, student_id)
    return [_to_student_read(row) for row in rows]


@logged("records_requests.read_student", fields=("student_id",))
async def get_student_request(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    request_id: uuid.UUID,
) -> RecordsRequestRead:
    """Read one records request belonging to the authenticated student."""
    row = await repository.get_by_id(db, request_id)
    if row is None or row.student_id != student_id:
        raise ResourceNotFoundError
    return _to_student_read(row)


@logged("records_requests.download_document", fields=("student_id",))
async def get_student_document(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    request_id: uuid.UUID,
) -> tuple[bytes, str]:
    """Return the issued PDF bytes and filename for the owning student only."""
    row = await repository.get_by_id(db, request_id)
    if row is None or row.student_id != student_id:
        raise ResourceNotFoundError
    if row.state != STATE_ISSUED or not row.document_pdf:
        raise RecordsDocumentNotIssuedError
    filename = (
        "official-transcript.pdf"
        if row.request_type == TYPE_TRANSCRIPT
        else "honorable-dismissal.pdf"
    )
    return row.document_pdf, filename


@logged("records_requests.list_admin")
async def list_admin_requests(
    db: AsyncSession,
    *,
    position: str,
    department_id: str | None,
    college_id: str | None,
) -> list[AdminRecordsRequestRead]:
    """List records requests visible to the caller's administrative scope."""
    if position in {"registrar", "superadmin"}:
        rows = await repository.list_for_students(db, None)
    elif position in {"dean", "chairperson", "chair"}:
        program_ids = await curriculum.program_ids_in_scope(
            db,
            department=department_id if position in {"chairperson", "chair"} else None,
            college=college_id if position == "dean" else None,
        )
        student_ids = (
            await users.student_ids_in_programs(db, program_ids) if program_ids else []
        )
        rows = await repository.list_for_students(db, student_ids)
    else:
        rows = []
    return await _to_admin_reads(db, rows)


@logged("records_requests.decide", fields=("reviewer_id",))
async def decide_request(
    db: AsyncSession,
    *,
    request_id: uuid.UUID,
    decision: str,
    remarks: str | None,
    reviewer_id: uuid.UUID,
    position: str,
    client_ip: str | None,
) -> AdminRecordsRequestRead:
    """Issue (only when clearance has zero open holds) or reject a records request."""
    if position not in {"registrar", "superadmin"}:
        raise InsufficientRoleError

    row = await repository.get_by_id(db, request_id, lock=True)
    if row is None:
        raise ResourceNotFoundError
    if row.state != STATE_PENDING_CLEARANCE:
        raise RecordsRequestAlreadyDecidedError

    now = datetime.now(UTC)

    if decision == DECISION_REJECT:
        cleaned_remarks = (remarks or "").strip()
        if not cleaned_remarks:
            raise RecordsDecisionRemarksRequiredError
        row.state = STATE_REJECTED
        row.remarks = cleaned_remarks
        row.decided_by = reviewer_id
        row.decided_at = now
        audit.stage(
            db,
            action=AUDIT_ACTION_REJECTED,
            actor_id=reviewer_id,
            target_type="records_request",
            target_id=row.id,
            prior_state={"state": STATE_PENDING_CLEARANCE},
            new_state={"state": STATE_REJECTED},
            payload={
                "request_type": row.request_type,
                "client_ip": client_ip,
            },
            occurred_at=now,
        )
        await db.commit()
        await db.refresh(row)
        return (await _to_admin_reads(db, [row]))[0]

    profile = await users.get_student_profile(db, row.student_id)
    if profile is None:
        raise ResourceNotFoundError

    holds = await billing.get_student_holds(
        db,
        student_id=row.student_id,
        has_financial_hold=profile.has_financial_hold,
        has_academic_hold=profile.has_academic_hold,
    )
    if holds:
        holds_payload = [
            {
                "type": hold.type,
                "office": hold.office,
                "description": hold.description,
                "amountOutstanding": hold.amount_outstanding,
                "currency": hold.currency,
            }
            for hold in holds
        ]
        await db.rollback()
        raise RecordsClearanceIncompleteError(holds_payload)

    program = await curriculum.get_program(db, profile.program_id)
    program_name = program.name if program is not None else "Unknown Program"
    code = secrets.token_urlsafe(24)
    pdf_bytes = await _render_document(
        db,
        row=row,
        program_name=program_name,
        issued_at=now,
        verification_code=code,
    )

    row.state = STATE_ISSUED
    cleaned_remarks = (remarks or "").strip()
    row.remarks = cleaned_remarks or None
    row.decided_by = reviewer_id
    row.decided_at = now
    row.issued_at = now
    row.verification_code = code
    row.verification_code_hash = _hash_code(code)
    row.document_pdf = pdf_bytes
    audit.stage(
        db,
        action=AUDIT_ACTION_ISSUED,
        actor_id=reviewer_id,
        target_type="records_request",
        target_id=row.id,
        prior_state={"state": STATE_PENDING_CLEARANCE},
        new_state={"state": STATE_ISSUED},
        payload={
            "request_type": row.request_type,
            "client_ip": client_ip,
        },
        occurred_at=now,
    )
    await db.commit()
    await db.refresh(row)
    return (await _to_admin_reads(db, [row]))[0]


@logged("records_requests.verify")
async def verify_record(
    db: AsyncSession,
    *,
    code: str,
) -> RecordsVerificationRead:
    """Publicly verify an issued document code, returning only type, name, and date."""
    if not _CODE_PATTERN.fullmatch(code):
        raise ResourceNotFoundError
    row = await repository.get_issued_by_verification_hash(db, _hash_code(code))
    if row is None or row.issued_at is None:
        raise ResourceNotFoundError
    identity = await users.schedule_identity(db, row.student_id)
    if identity is None:
        raise ResourceNotFoundError
    return RecordsVerificationRead(
        type=row.request_type,  # type: ignore[arg-type]
        student_name=identity.full_name,
        issued_at=_utc(row.issued_at),
    )


async def has_issued_honorable_dismissal(
    db: AsyncSession,
    student_id: uuid.UUID,
) -> bool:
    """Return whether a student has been issued a Certificate of Honorable Dismissal."""
    return await repository.has_issued_honorable_dismissal(db, student_id)
