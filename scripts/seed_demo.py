"""Seed one shared demo account per portal, for teammates trying the system.

Superadmin-created accounts get a mailed temporary password and must enroll an
authenticator on first sign-in, so an account set up by one person cannot be
used by the next. This script gives every demo account a known password, no
forced change, and (for the roles that require MFA) one pre-enrolled TOTP seed
that everyone adds to their authenticator app.

Run it after ``seed_iam``, never against production. The staging deploy runs it
after every migration, so the accounts are reset on each staging release::

    uv run python -m scripts.seed_demo
    uv run python -m scripts.seed_demo --password 'SomethingElse123!'

Accounts (portal: how to sign in):

Student
    student number ``2026-00001-DM-0``, birthdate ``2005-01-15``. No MFA.
Faculty
    employee id ``2026-00002-DM-0``, then a TOTP code.
Admin (Registrar)
    ``demo-admin@example.com``, then a TOTP code.
Admin (College Dean, CCIS)
    ``demo-dean@example.com``, then a TOTP code. Scoped to the College of
    Computer and Information Sciences.
Admin (College Dean, CAF)
    ``demo-dean-caf@example.com``, then a TOTP code. Scoped to the College of
    Accountancy and Finance, the college of BSA, so a demo shift from BSCS to BSA
    can be released by one Dean and accepted by the other.
Admin (Department Chair, Computer Science)
    ``demo-chair@example.com``, then a TOTP code. Scoped to the Computer
    Science department (a Chair's scope is a department, never a college).
Admin (Finance)
    ``demo-finance@example.com``, then a TOTP code.
Superadmin
    ``demo-superadmin@example.com``, then a TOTP code.

Idempotent, and a re-run is also the reset: it restores the password, the TOTP
seed, and clears any lockout, so a teammate who changed the password or locked
the account out does not break it for everyone else.

It also gives each shift target program that has no curriculum a small one named
``Demo curriculum`` (not an official PUP curriculum), so the Registrar can apply
a demo shift. A program with any other active curriculum is never touched.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import func, select

from cbpupsis_core.config import settings
from cbpupsis_database.models.academics import AcademicTerm
from cbpupsis_database.models.auth import MfaType
from cbpupsis_database.models.curriculum import (
    Course,
    Curriculum,
    CurriculumCourse,
    Program,
)
from cbpupsis_database.models.iam import Group
from cbpupsis_database.models.users import User
from cbpupsis_database.session import AsyncSessionLocal
from cbpupsis_shared.domains.auth import repository as auth_repository
from cbpupsis_shared.domains.auth.constants import PASSWORD_MIN_LENGTH
from cbpupsis_shared.domains.auth.security import (
    encrypt_secret,
    hash_password,
    totp_provisioning_uri,
)
from cbpupsis_shared.domains.curriculum.classification import classify_course_code
from cbpupsis_shared.domains.iam import service as iam_service
from cbpupsis_shared.domains.iam.constants import SUPERADMIN_GROUP
from cbpupsis_shared.domains.users import repository as users_repository
from cbpupsis_shared.domains.users import service as users_service
from cbpupsis_shared.domains.users.constants import AccountRole
from cbpupsis_shared.domains.users.schemas import AccountCreate

DEFAULT_PASSWORD = "DemoPassword123!"

#: A fixed RFC 6238 Base32 seed, so every teammate's authenticator shows the
#: same codes. Demo-only: it is in the repository, so it protects nothing.
DEFAULT_TOTP_SECRET = "UB4LBXS3FTK3K25EM6UQHV7Z6V45H77O"

CCIS = "College of Computer and Information Sciences"
CAF = "College of Accountancy and Finance"

#: Deploy environment names (``ENVIRONMENT_NAME`` in deploy.yml) that are
#: production. Checked as well as ``settings.environment``, because the deploy
#: migrate job does not set ``ENVIRONMENT`` for the scripts it runs.
PRODUCTION_NAMES = frozenset({"prod", "production"})

#: The program the demo student is attached to. Created when missing, because
#: the curriculum domain has no write path yet.
DEMO_PROGRAM = (
    "BSCS",
    "Bachelor of Science in Computer Science",
    "Computer Science",
    Decimal("150.0"),
)


#: Stored as the curriculum version, so every screen that shows the version says
#: this is demo data.
DEMO_CURRICULUM = "Demo curriculum"
DEMO_CURRICULUM_PROGRAMS = ("BSA", "BSBA-MM", "BSCE", "BSPSY", "BSED-ENG")

#: First-year demo courses: (semester, code, title, lecture units). ``{program}``
#: becomes the program code. The shared courses match ``seed_demo_data``, whose
#: sections a shifted demo student can then enroll in.
DEMO_CURRICULUM_COURSES: list[tuple[str, str, str, str]] = [
    ("first", "GEED 004", "Purposive Communication", "3"),
    ("first", "GEED 005", "Understanding the Self", "3"),
    ("first", "MATH 101", "Mathematics in the Modern World", "3"),
    ("first", "PATHFIT 1", "Movement Competency Training", "2"),
    ("first", "DEMO {program} 1", "Introduction to {program} (Demo)", "3"),
    ("first", "DEMO {program} 2", "{program} Fundamentals (Demo)", "3"),
    ("second", "DEMO GE 1", "General Education 1 (Demo)", "3"),
    ("second", "DEMO GE 2", "General Education 2 (Demo)", "3"),
    ("second", "PATHFIT 2", "Exercise-Based Fitness Activities", "2"),
    ("second", "DEMO {program} 3", "{program} Methods (Demo)", "3"),
    ("second", "DEMO {program} 4", "{program} Practice (Demo)", "3"),
]


@dataclass(frozen=True)
class DemoAccount:
    label: str
    account: AccountCreate | None
    email: str
    mfa: bool


ACCOUNTS: list[DemoAccount] = [
    DemoAccount(
        label="Student",
        email="demo-student@example.com",
        mfa=False,
        account=AccountCreate(
            first_name="Demo",
            surname="Student",
            email="demo-student@example.com",
            role=AccountRole.student,
            institutional_id="2026-00001-DM-0",
            birthdate=date(2005, 1, 15),
            program=DEMO_PROGRAM[0],
            year_level=1,
        ),
    ),
    DemoAccount(
        label="Faculty",
        email="demo-faculty@example.com",
        mfa=True,
        account=AccountCreate(
            first_name="Demo",
            surname="Faculty",
            email="demo-faculty@example.com",
            role=AccountRole.faculty,
            institutional_id="2026-00002-DM-0",
            department="Computer Science",
            college="College of Computer and Information Sciences",
        ),
    ),
    DemoAccount(
        label="Admin (Registrar)",
        email="demo-admin@example.com",
        mfa=True,
        account=AccountCreate(
            first_name="Demo",
            surname="Admin",
            email="demo-admin@example.com",
            role=AccountRole.admin_registrar,
        ),
    ),
    DemoAccount(
        label="Admin (College Dean, CCIS)",
        email="demo-dean@example.com",
        mfa=True,
        account=AccountCreate(
            first_name="Demo",
            surname="Dean",
            email="demo-dean@example.com",
            role=AccountRole.admin_dean,
            college=CCIS,
        ),
    ),
    DemoAccount(
        label="Admin (College Dean, CAF)",
        email="demo-dean-caf@example.com",
        mfa=True,
        account=AccountCreate(
            first_name="Demo",
            surname="Dean CAF",
            email="demo-dean-caf@example.com",
            role=AccountRole.admin_dean,
            college=CAF,
        ),
    ),
    DemoAccount(
        label="Admin (Department Chair, Computer Science)",
        email="demo-chair@example.com",
        mfa=True,
        account=AccountCreate(
            first_name="Demo",
            surname="Chair",
            email="demo-chair@example.com",
            role=AccountRole.admin_chairperson,
            department="Computer Science",
        ),
    ),
    DemoAccount(
        label="Admin (Finance)",
        email="demo-finance@example.com",
        mfa=True,
        account=AccountCreate(
            first_name="Demo",
            surname="Finance",
            email="demo-finance@example.com",
            role=AccountRole.admin_finance,
        ),
    ),
    # Not an AccountRole: Superadmins are never created through the API.
    DemoAccount(
        label="Superadmin",
        email="demo-superadmin@example.com",
        mfa=True,
        account=None,
    ),
]


async def _ensure_program(session) -> None:
    code, name, department, units = DEMO_PROGRAM
    exists = await session.scalar(
        select(Program.id).where(func.upper(Program.code) == code)
    )
    if exists is None:
        session.add(
            Program(
                code=code,
                name=name,
                department=department,
                college=CCIS,
                total_units_required=units,
                is_active=True,
            )
        )
        await session.commit()


async def _semester_labels(session) -> dict[str, str]:
    """How this database spells the two semesters; a load matches by exact label.

    The current term's spelling wins, then the newest term's.
    """
    labels = {"first": "first", "second": "second"}
    terms = await session.scalars(
        select(AcademicTerm.semester).order_by(
            AcademicTerm.is_current, AcademicTerm.start_date
        )
    )
    for label in terms:
        lowered = label.strip().lower()
        if "first" in lowered or "1st" in lowered:
            labels["first"] = label
        elif "second" in lowered or "2nd" in lowered:
            labels["second"] = label
    return labels


async def _demo_course(session, code: str, title: str, units: str) -> uuid.UUID:
    """Return the course with ``code``, created only when the catalog lacks it."""
    course_id = await session.scalar(
        select(Course.id).where(func.upper(Course.course_code) == code.upper())
    )
    if course_id is not None:
        return course_id
    is_nstp, pe_sequence = classify_course_code(code)
    course = Course(
        course_code=code,
        title=title,
        lecture_units=Decimal(units),
        is_nstp=is_nstp,
        pe_sequence=pe_sequence,
    )
    session.add(course)
    await session.flush()
    return course.id


async def _ensure_demo_curricula(session) -> None:
    """Give each shift target program with no curriculum a small demo one."""
    labels = await _semester_labels(session)
    for code in DEMO_CURRICULUM_PROGRAMS:
        program_id = await session.scalar(
            select(Program.id).where(func.upper(Program.code) == code)
        )
        if program_id is None:
            print(f"Skipped demo curriculum: no program {code}")
            continue
        versions = list(
            await session.scalars(
                select(Curriculum).where(Curriculum.program_id == program_id)
            )
        )
        demo = next((v for v in versions if v.curriculum_year == DEMO_CURRICULUM), None)
        if any(v.is_active and v is not demo for v in versions):
            # A real curriculum exists: it must be the one a shift resolves to.
            if demo is not None:
                demo.is_active = False
            continue
        if demo is None:
            # No admission year: a published curriculum that has one wins.
            demo = Curriculum(program_id=program_id, curriculum_year=DEMO_CURRICULUM)
            session.add(demo)
        demo.is_active = True
        await session.flush()
        placed = {
            row.course_id: row
            for row in await session.scalars(
                select(CurriculumCourse).where(
                    CurriculumCourse.curriculum_id == demo.id
                )
            )
        }
        for semester, course_code, title, units in DEMO_CURRICULUM_COURSES:
            course_id = await _demo_course(
                session,
                course_code.format(program=code),
                title.format(program=code),
                units,
            )
            row = placed.get(course_id)
            if row is None:
                row = CurriculumCourse(
                    curriculum_id=demo.id, course_id=course_id, year_level=1
                )
                session.add(row)
            row.semester = labels[semester]
        print(f"Demo curriculum ready: {code}")
    await session.commit()


async def _create(session, demo: DemoAccount, password_hash: str) -> uuid.UUID:
    """Stage a new account with its profiles and role group; commit."""
    if demo.account is None:
        user_id = uuid.uuid4()
        users_repository.add_user(
            session,
            email=demo.email,
            password_hash=password_hash,
            full_name="Demo Superadmin",
            user_id=user_id,
            email_verified_at=datetime.now(UTC),
        )
        group_id = await session.scalar(
            select(Group.id).where(Group.name == SUPERADMIN_GROUP)
        )
        await session.flush()
        await iam_service.add_user_to_group(session, user_id, group_id)
        return user_id

    program_id = await users_service.check_new_account(session, demo.account)
    [user_id] = await users_service.stage_accounts(
        session,
        [
            users_service.NewAccount(
                account=demo.account,
                password_hash=password_hash,
                expires_at=datetime.now(UTC),
                program_id=program_id,
            )
        ],
    )
    await iam_service.stage_new_members(
        session, [(user_id, users_service.role_group(demo.account.role))]
    )
    await session.commit()
    return user_id


async def _reset_credentials(
    session, user_id: uuid.UUID, password_hash: str, totp_secret: str, mfa: bool
) -> None:
    """Restore the shared password and TOTP seed, and lift any lockout."""
    user = await session.get(User, user_id)
    user.password_hash = password_hash
    user.password_change_required = False
    user.temporary_password_expires_at = None
    user.is_active = True
    if user.email_verified_at is None:
        user.email_verified_at = datetime.now(UTC)
    await auth_repository.delete_authentication_lockout(session, user_id)
    await auth_repository.delete_authentication_failures(session, user_id)

    if mfa:
        credential = await auth_repository.get_mfa_credential(
            session, user_id=user_id, mfa_type=MfaType.totp
        )
        if credential is None:
            auth_repository.add_mfa_credential(
                session,
                user_id=user_id,
                mfa_type=MfaType.totp,
                totp_secret=encrypt_secret(totp_secret),
                is_enrolled=True,
            )
        else:
            credential.totp_secret = encrypt_secret(totp_secret)
            credential.totp_last_counter = None
            credential.is_enrolled = True
    await session.commit()


async def seed_demo(password: str, totp_secret: str) -> int:
    deploy_name = os.environ.get("ENVIRONMENT_NAME", "").strip().lower()
    if settings.environment == "production" or deploy_name in PRODUCTION_NAMES:
        print("Refusing to seed shared demo accounts in production.", file=sys.stderr)
        return 1
    if len(password) < PASSWORD_MIN_LENGTH:
        print(
            f"Password must be at least {PASSWORD_MIN_LENGTH} characters.",
            file=sys.stderr,
        )
        return 1

    password_hash = await asyncio.to_thread(hash_password, password)
    async with AsyncSessionLocal() as session:
        if await session.scalar(select(Group.id).limit(1)) is None:
            print("No IAM groups; run seed_iam first.", file=sys.stderr)
            return 1
        await _ensure_program(session)
        await _ensure_demo_curricula(session)

        for demo in ACCOUNTS:
            user_id = await session.scalar(
                select(User.id).where(User.email == demo.email)
            )
            created = user_id is None
            if created:
                user_id = await _create(session, demo, password_hash)
            await _reset_credentials(
                session, user_id, password_hash, totp_secret, demo.mfa
            )
            print(f"{'Created' if created else 'Reset'} {demo.label}: {demo.email}")

    print(f"\nPassword for every demo account: {password}")
    print(f"TOTP seed (Faculty, Admins, Superadmin): {totp_secret}")
    print(f"  {totp_provisioning_uri(totp_secret, 'demo@cbpupsis')}")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--password",
        default=os.environ.get("DEMO_PASSWORD", DEFAULT_PASSWORD),
        help="Password for every demo account. Defaults to $DEMO_PASSWORD.",
    )
    parser.add_argument(
        "--totp-secret",
        default=os.environ.get("DEMO_TOTP_SECRET", DEFAULT_TOTP_SECRET),
        help="Base32 TOTP seed shared by the MFA accounts.",
    )
    args = parser.parse_args()
    raise SystemExit(asyncio.run(seed_demo(args.password, args.totp_secret)))


if __name__ == "__main__":
    main()
