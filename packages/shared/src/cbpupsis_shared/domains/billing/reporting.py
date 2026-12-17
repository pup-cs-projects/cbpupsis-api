"""Collection and revenue totals per term and program for Finance (US-RPT-003).

Totals only: no student id, name, or number leaves this module. Each account is
read from its stored assessment snapshot, so a student who later shifted is
still counted under the program they were assessed in.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from decimal import ROUND_DOWN, Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_shared.domains.billing import repository
from cbpupsis_shared.domains.billing.assessment import (
    StoredAssessment,
    covered_fee_codes,
)
from cbpupsis_shared.domains.billing.schemas import TermProgramCollection
from cbpupsis_shared.domains.users import client as users_client

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
FEE_TYPES: tuple[str, ...] = (
    "TUITION",
    "REGISTRATION",
    "LAB",
    "MISC",
    "LATE_PENALTY",
    "OTHER",
)


def _snapshot(raw: dict | None) -> StoredAssessment | None:
    if not raw:
        return None
    try:
        return StoredAssessment.model_validate(raw)
    except ValueError:
        return None


def _payable_lines(
    stored: StoredAssessment | None, penalty: Decimal
) -> dict[str, Decimal]:
    """The fee lines the student must pay: assessed lines FHE does not cover."""
    lines: dict[str, Decimal] = {}
    if stored is not None:
        covered = covered_fee_codes(stored.inputs)
        for line in stored.assessment.lines:
            if line.code not in covered:
                lines[line.code] = lines.get(line.code, ZERO) + Decimal(line.amount)
    if penalty > 0:
        lines["LATE_PENALTY"] = penalty
    return {code: amount for code, amount in lines.items() if amount > 0}


def split_collected(paid: Decimal, lines: dict[str, Decimal]) -> dict[str, Decimal]:
    """Split ``paid`` across ``lines`` in proportion to each, to the centavo.

    A line never receives more than it charges; centavos lost to rounding go to
    the lines with the largest remainders, and anything paid beyond every line
    goes to OTHER. The parts always sum to ``paid``.
    """
    split = dict.fromkeys(lines, ZERO)
    if paid <= 0:
        return split
    payable = sum(lines.values(), ZERO)
    applied = min(paid, payable)
    if payable > 0:
        exact = {code: applied * amount / payable for code, amount in lines.items()}
        for code, value in exact.items():
            split[code] = value.quantize(CENT, rounding=ROUND_DOWN)
        left = applied - sum(split.values(), ZERO)
        order = sorted(
            exact,
            key=lambda code: (exact[code] - split[code], lines[code]),
            reverse=True,
        )
        index = 0
        while left > 0 and order:
            code = order[index % len(order)]
            if split[code] < lines[code]:
                split[code] += CENT
                left -= CENT
            index += 1
    if paid > applied:
        split["OTHER"] = split.get("OTHER", ZERO) + (paid - applied)
    return split


async def term_program_collections(
    db: AsyncSession, term_ids: list[uuid.UUID]
) -> list[TermProgramCollection]:
    """Assessed, FHE covered, collected, and outstanding per term and program."""
    accounts = await repository.list_term_billing_accounts(db, term_ids)
    snapshots = {
        account.id: _snapshot(account.assessment_snapshot) for account in accounts
    }
    missing = [
        account.student_id for account in accounts if snapshots[account.id] is None
    ]
    profile_programs = (
        {
            profile.user_id: profile.program_id
            for profile in await users_client.list_student_profiles(db, missing)
        }
        if missing
        else {}
    )

    totals: dict[tuple[uuid.UUID, uuid.UUID], dict[str, Decimal]] = defaultdict(
        lambda: defaultdict(lambda: ZERO)
    )
    fees: dict[tuple[uuid.UUID, uuid.UUID], dict[str, Decimal]] = defaultdict(
        lambda: defaultdict(lambda: ZERO)
    )
    students: dict[tuple[uuid.UUID, uuid.UUID], int] = defaultdict(int)
    for account in accounts:
        stored = snapshots[account.id]
        program_id = (
            stored.inputs.program_id
            if stored is not None
            else profile_programs.get(account.student_id)
        )
        if program_id is None:
            continue
        key = (account.academic_term_id, program_id)
        penalty = account.late_penalty_amount or ZERO
        assessed = (account.gross_amount or ZERO) + penalty
        covered = account.fhe_subsidy_amount or ZERO
        paid = account.amount_paid or ZERO
        students[key] += 1
        totals[key]["assessed"] += assessed
        totals[key]["fhe_covered"] += covered
        totals[key]["collected"] += paid
        totals[key]["outstanding"] += max(assessed - covered - paid, ZERO)
        for code, amount in split_collected(
            paid, _payable_lines(stored, penalty)
        ).items():
            fees[key][code] += amount

    return [
        TermProgramCollection(
            term_id=term_id,
            program_id=program_id,
            students=students[(term_id, program_id)],
            assessed=totals[(term_id, program_id)]["assessed"],
            fhe_covered=totals[(term_id, program_id)]["fhe_covered"],
            collected=totals[(term_id, program_id)]["collected"],
            outstanding=totals[(term_id, program_id)]["outstanding"],
            by_fee={code: fees[(term_id, program_id)][code] for code in FEE_TYPES},
        )
        for term_id, program_id in sorted(totals, key=lambda k: (str(k[0]), str(k[1])))
    ]
