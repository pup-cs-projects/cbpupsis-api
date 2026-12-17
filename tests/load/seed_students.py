"""Seed the synthetic students the dashboard load test signs in as.

Creates ``--count`` student accounts (default 5,000), pre-verified, with one
shared password and no forced password change, each in the student role group
so it holds ReadDashboard. Identities come from tests/load/students.py: student
numbers ``2099-NNNNN-LT-0``, birthdate 2005-01-15, emails on example.com.

LOCAL DATABASES ONLY. The settings fall back to env/admin/env.dev, which points
at the team's shared Neon database, so this script refuses any DATABASE_URL
whose host is not localhost / 127.0.0.1 / ::1 and prints the host it will
write to before it writes. Export DATABASE_URL in the shell first (see
tests/load/README.md). There is deliberately no override flag.

Run after ``alembic upgrade head``, ``scripts.seed_iam``, and
``scripts.seed_programs``, from the repository root::

    uv run python -m tests.load.seed_students --count 5000

Idempotent: students that already exist are left as they are, so a re-run
only fills the gaps. To remove them, drop the throwaway database.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import UTC, datetime
from urllib.parse import urlsplit

from sqlalchemy import update

from cbpupsis_core.config import settings
from cbpupsis_database.models.users import User
from cbpupsis_database.session import AsyncSessionLocal
from cbpupsis_shared.domains.auth.security import hash_password
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.users import service as users_service
from cbpupsis_shared.domains.users.constants import AccountRole
from cbpupsis_shared.domains.users.schemas import AccountCreate
from tests.load.students import (
    BIRTHDATE,
    DEFAULT_PASSWORD,
    MAX_STUDENTS,
    student_email,
    student_number,
)

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
BATCH_SIZE = 500


def database_host() -> str:
    """The host DATABASE_URL points at, as the app would connect to it."""
    return urlsplit(settings.database_url).hostname or ""


def _account(index: int, program: str) -> AccountCreate:
    return AccountCreate(
        first_name="Load",
        surname=f"Student {index:05d}",
        email=student_email(index),
        role=AccountRole.student,
        institutional_id=student_number(index),
        birthdate=BIRTHDATE,
        program=program,
        year_level=1,
    )


async def _seed_batch(session, indexes: range, program: str, password_hash: str) -> int:
    """Create the missing students in ``indexes``; return how many were new."""
    accounts = [_account(i, program) for i in indexes]
    problems, program_ids = await users_service.find_account_problems(session, accounts)
    taken = {p.index for p in problems if p.taken}
    other = [p for p in problems if not p.taken]
    if other:
        users_service.raise_for_problems(other)

    new = [a for n, a in enumerate(accounts) if n not in taken]
    if not new:
        return 0
    now = datetime.now(UTC)
    user_ids = await users_service.stage_accounts(
        session,
        [
            users_service.NewAccount(
                account=account,
                password_hash=password_hash,
                expires_at=now,
                program_id=users_service.program_id_for(account, program_ids),
            )
            for account in new
        ],
    )
    group = users_service.role_group(AccountRole.student)
    await iam_service.stage_new_members(session, [(uid, group) for uid in user_ids])
    # Accounts staged this way carry a temporary password that must be changed
    # on first sign-in; the load test signs in with the shared one instead.
    await session.execute(
        update(User)
        .where(User.id.in_(user_ids))
        .values(password_change_required=False, temporary_password_expires_at=None)
    )
    await session.commit()
    return len(new)


async def seed_students(count: int, first: int, password: str, program: str) -> int:
    host = database_host()
    print(f"DATABASE_URL host: {host or '(none)'}")
    if host not in LOCAL_HOSTS or settings.environment == "production":
        print(
            "Refusing to seed: synthetic load-test students go only into a local "
            "throwaway database. Export DATABASE_URL pointing at localhost.",
            file=sys.stderr,
        )
        return 1

    password_hash = await asyncio.to_thread(hash_password, password)
    created = 0
    last = first + count - 1
    async with AsyncSessionLocal() as session:
        for start in range(first, last + 1, BATCH_SIZE):
            batch = range(start, min(start + BATCH_SIZE, last + 1))
            created += await _seed_batch(session, batch, program, password_hash)
            print(f"  {batch.stop - first}/{count}")
    print(f"Created {created}, reused {count - created} synthetic students.")
    print(f"Password: {password}  Birthdate: {BIRTHDATE.isoformat()}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int, default=5000)
    parser.add_argument("--first", type=int, default=1)
    parser.add_argument("--password", default=DEFAULT_PASSWORD)
    parser.add_argument(
        "--program", default="BSCS", help="Program code (seed_programs creates it)."
    )
    args = parser.parse_args()
    if args.count < 1 or args.first < 1 or args.first + args.count - 1 > MAX_STUDENTS:
        parser.error(f"student indexes must stay within 1..{MAX_STUDENTS}")
    raise SystemExit(
        asyncio.run(seed_students(args.count, args.first, args.password, args.program))
    )


if __name__ == "__main__":
    main()
