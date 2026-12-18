"""Add degree programs in other colleges so a student has a shift target.

Staging only had BSCS and BSIT, both in the College of Computer and
Information Sciences, so the shift request form had nothing real to offer.
This inserts a handful of real PUP Sta. Mesa programs from other colleges,
each only when its code is not present yet, so a row someone already created,
renamed, or deactivated is never overwritten.

It also records the college of BSCS and BSIT where it is missing (or was
stored as the "CCIS" abbreviation), because a College Dean's scope compares
the Dean's college with the program's college exactly.

Reference data, safe on every environment. Expand only: no schema change.

Revision ID: s6_shift_target_programs
Revises: s6_grade_appeals_grants
"""

import uuid
from decimal import Decimal

import sqlalchemy as sa
from alembic import op

revision = "s6_shift_target_programs"
down_revision = "s6_grade_appeals_grants"
branch_labels = None
depends_on = None

CCIS = "College of Computer and Information Sciences"

#: (code, name, department, college, total units required)
PROGRAMS: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "BSA",
        "Bachelor of Science in Accountancy",
        "Accountancy",
        "College of Accountancy and Finance",
        "176.0",
    ),
    (
        "BSBA-MM",
        "Bachelor of Science in Business Administration major in "
        "Marketing Management",
        "Marketing Management",
        "College of Business Administration",
        "153.0",
    ),
    (
        "BSCE",
        "Bachelor of Science in Civil Engineering",
        "Civil Engineering",
        "College of Engineering",
        "192.0",
    ),
    (
        "BSPSY",
        "Bachelor of Science in Psychology",
        "Psychology",
        "College of Social Sciences and Development",
        "152.0",
    ),
    (
        "BSED-ENG",
        "Bachelor of Secondary Education major in English",
        "English",
        "College of Education",
        "165.0",
    ),
)

programs = sa.table(
    "programs",
    sa.column("id", sa.Uuid),
    sa.column("code", sa.String),
    sa.column("name", sa.String),
    sa.column("department", sa.String),
    sa.column("college", sa.String),
    sa.column("total_units_required", sa.Numeric),
    sa.column("is_active", sa.Boolean),
)


def upgrade() -> None:
    bind = op.get_bind()
    for code, name, department, college, units in PROGRAMS:
        exists = bind.scalar(
            sa.select(programs.c.id).where(sa.func.upper(programs.c.code) == code)
        )
        if exists is not None:
            continue
        bind.execute(
            programs.insert().values(
                id=uuid.uuid4(),
                code=code,
                name=name,
                department=department,
                college=college,
                total_units_required=Decimal(units),
                is_active=True,
            )
        )
    bind.execute(
        programs.update()
        .where(sa.func.upper(programs.c.code).in_(("BSCS", "BSIT")))
        .where(sa.or_(programs.c.college.is_(None), programs.c.college == "CCIS"))
        .values(college=CCIS)
    )


def downgrade() -> None:
    # Reference rows may already be referenced by shift requests or student
    # profiles, so they stay; the college backfill is harmless to keep.
    pass
