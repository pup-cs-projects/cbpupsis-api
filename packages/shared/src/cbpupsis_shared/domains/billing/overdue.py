"""Caller-owned, row-locked overdue processing under the approved fixed rule."""

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from cbpupsis_core.events import Event
from cbpupsis_shared.domains.audit import client as audit
from cbpupsis_shared.domains.billing import repository
from cbpupsis_shared.domains.billing.constants import (
    LATE_PAYMENT_FINE,
    LATE_PAYMENT_RULE,
    MAX_ACCOUNT_AMOUNT,
)
from cbpupsis_shared.domains.billing.exceptions import BillingAccountUnavailableError
from cbpupsis_shared.outbox import publish_transactional

MANILA = timezone(timedelta(hours=8))


def account_balance(row) -> Decimal:
    return max(
        row.gross_amount
        + row.late_penalty_amount
        - row.fhe_subsidy_amount
        - row.amount_paid,
        Decimal(0),
    )


def late_penalty_due(row, now: datetime, *, gross: Decimal, subsidy: Decimal) -> bool:
    """Whether overdue processing at ``now`` adds the fine; pure, no writes.

    ``gross`` and ``subsidy`` are passed so a read-only caller can ask with a
    reconciled subsidy it has not written. Raises when the fine would overflow
    the account, exactly as staging it would.
    """
    if now.astimezone(MANILA).date() <= row.due_date:
        return False
    principal_due = gross - subsidy - row.amount_paid
    if principal_due <= 0 or row.late_penalty_applied_at is not None:
        return False
    if gross - subsidy + LATE_PAYMENT_FINE > MAX_ACCOUNT_AMOUNT:
        raise BillingAccountUnavailableError
    return True


async def stage_overdue(db, row, *, as_of: datetime | None = None) -> None:
    """Caller owns the account lock and commit; no independent transaction here."""
    now = as_of or datetime.now(UTC)
    if now.astimezone(MANILA).date() <= row.due_date:
        return
    if late_penalty_due(
        row, now, gross=row.gross_amount, subsidy=row.fhe_subsidy_amount
    ):
        row.late_penalty_amount = LATE_PAYMENT_FINE
        row.late_penalty_applied_at = now
        audit.stage(
            db,
            action="billing.late_penalty_applied",
            actor_id=None,
            target_type="student_billing_account",
            target_id=row.id,
            prior_state={"latePenaltyAmount": "0.00"},
            new_state={"latePenaltyAmount": f"{LATE_PAYMENT_FINE:.2f}"},
            payload={
                "rule": LATE_PAYMENT_RULE,
                "studentId": str(row.student_id),
                "termId": str(row.academic_term_id),
                "dueDate": row.due_date.isoformat(),
                "timeUtc8": now.astimezone(MANILA).isoformat(),
            },
            occurred_at=now,
        )
    balance = account_balance(row)
    if balance > 0 and row.overdue_notified_at is None:
        row.overdue_notified_at = now
        publish_transactional(
            db,
            Event(
                name="billing.account_overdue",
                payload={
                    "user_id": str(row.student_id),
                    "billing_account_id": str(row.id),
                    "term_id": str(row.academic_term_id),
                    "amount": f"{balance:.2f}",
                    "due_date": row.due_date.isoformat(),
                    "penalty_amount": f"{row.late_penalty_amount:.2f}",
                    "rule": LATE_PAYMENT_RULE,
                },
            ),
        )
    await db.flush()


async def sweep_overdue_accounts(db, *, as_of: datetime | None = None) -> int:
    """Daily job: stage the overdue notice for every account that now owes one.

    One transaction per account, so one bad row cannot hold back the rest.
    ``overdue_notified_at`` makes a rerun on the same day a no-op. Returns how
    many accounts were notified.
    """
    now = as_of or datetime.now(UTC)
    today = now.astimezone(MANILA).date()
    notified = 0
    for account_id in await repository.list_overdue_unnotified_account_ids(
        db, before=today
    ):
        row = await repository.lock_billing_account(db, account_id)
        if row is None or row.overdue_notified_at is not None:
            await db.rollback()
            continue
        await stage_overdue(db, row, as_of=now)
        notified += row.overdue_notified_at is not None
        await db.commit()
    return notified
