"""Internal client for the billing domain: the extraction swap point."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.billing import reporting, service
from cbpupsis_shared.domains.billing.account import read_account, read_payments
from cbpupsis_shared.domains.billing.assessment import (
    AssessmentCourse,
    AssessmentInputs,
    AssessmentInvalid,
    AssessmentLine,
    AssessmentRead,
    StoredAssessment,
    calculate_assessment,
    read_stored_assessment,
    stage_assessment,
)
from cbpupsis_shared.domains.billing.exceptions import (
    IdempotencyKeyRequiredError,
    PaymentReceiptUnavailableError,
    WebhookSignatureInvalidError,
)
from cbpupsis_shared.domains.billing.overdue import sweep_overdue_accounts
from cbpupsis_shared.domains.billing.provider import (
    GatewayCreateResult,
    GatewayRejected,
    GatewayState,
    GatewayStatusResult,
    GatewayTimedOut,
    PaymentGateway,
    XenditGateway,
)
from cbpupsis_shared.domains.billing.reporting import FEE_TYPES as REPORT_FEE_TYPES
from cbpupsis_shared.domains.billing.schemas import (
    HoldRead,
    PaymentCreate,
    PaymentCreated,
    PaymentDetailRead,
    PaymentRead,
    ReconciliationResult,
    StudentBillingAccountRead,
    TermProgramCollection,
    XenditWebhook,
)
from cbpupsis_shared.domains.users.schemas import StudentProfileRead

__all__ = [
    "REPORT_FEE_TYPES",
    "AssessmentCourse",
    "AssessmentInputs",
    "AssessmentInvalid",
    "AssessmentLine",
    "AssessmentRead",
    "GatewayCreateResult",
    "GatewayRejected",
    "GatewayState",
    "GatewayStatusResult",
    "GatewayTimedOut",
    "HoldRead",
    "IdempotencyKeyRequiredError",
    "PaymentCreate",
    "PaymentCreated",
    "PaymentDetailRead",
    "PaymentGateway",
    "PaymentRead",
    "PaymentReceiptUnavailableError",
    "ReconciliationResult",
    "StoredAssessment",
    "StudentBillingAccountRead",
    "TermProgramCollection",
    "WebhookSignatureInvalidError",
    "XenditGateway",
    "XenditWebhook",
    "calculate_assessment",
    "create_payment",
    "get_receipt_payment",
    "get_student_billing",
    "get_student_holds",
    "get_student_holds_read_only",
    "get_total_outstanding_balance",
    "process_xendit_webhook",
    "read_account",
    "read_payment",
    "read_payments",
    "read_stored_assessment",
    "reconcile_payments",
    "stage_assessment",
    "sweep_overdue_accounts",
    "term_program_collections",
    "valid_webhook_token",
    "webhook_timestamp_is_fresh",
]


async def get_student_billing(
    db: AsyncSession, student_id: uuid.UUID, term_id: uuid.UUID
) -> StudentBillingAccountRead | None:
    return await service.get_student_billing(db, student_id, term_id)


async def get_total_outstanding_balance(
    db: AsyncSession, student_id: uuid.UUID
) -> Decimal:
    return await service.get_total_outstanding_balance(db, student_id)


async def get_student_holds(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    has_financial_hold: bool = False,
    has_academic_hold: bool = False,
    as_of: datetime | None = None,
) -> list[HoldRead]:
    return await service.get_student_holds(
        db,
        student_id=student_id,
        has_financial_hold=has_financial_hold,
        has_academic_hold=has_academic_hold,
        as_of=as_of,
    )


async def get_student_holds_read_only(
    db: AsyncSession,
    *,
    student_id: uuid.UUID,
    profile: StudentProfileRead | None,
    current_term_id: uuid.UUID | None,
    as_of: datetime | None = None,
) -> list[HoldRead]:
    """Holds for a read-only page: no lock, no write, same data."""
    return await service.get_student_holds_read_only(
        db,
        student_id=student_id,
        profile=profile,
        current_term_id=current_term_id,
        as_of=as_of,
    )


create_payment = service.create_payment
get_receipt_payment = service.get_receipt_payment
process_xendit_webhook = service.process_xendit_webhook
read_payment = service.read_payment
reconcile_payments = service.reconcile_payments
valid_webhook_token = service.valid_webhook_token
webhook_timestamp_is_fresh = service.webhook_timestamp_is_fresh


async def term_program_collections(
    db: AsyncSession, term_ids: list[uuid.UUID]
) -> list[TermProgramCollection]:
    """Billing totals per term and program, totals only (US-RPT-003)."""
    return await reporting.term_program_collections(db, term_ids)
