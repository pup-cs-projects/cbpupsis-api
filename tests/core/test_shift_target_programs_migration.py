"""The shift target programs data migration only fills gaps, never overwrites."""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "migrations"
    / "versions"
    / "s6_shift_target_programs.py"
)


def _load_migration():
    spec = importlib.util.spec_from_file_location("s6_shift_target_programs", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_upgrade(connection: sa.Connection) -> None:
    module = _load_migration()
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        module.upgrade()


def test_inserts_missing_programs_and_backfills_ccis_without_overwriting() -> None:
    engine = sa.create_engine("sqlite://")
    metadata = sa.MetaData()
    programs = sa.Table(
        "programs",
        metadata,
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("code", sa.String(20), unique=True),
        sa.Column("name", sa.String(255)),
        sa.Column("department", sa.String(100)),
        sa.Column("college", sa.String(100), nullable=True),
        sa.Column("total_units_required", sa.Numeric(5, 1)),
        sa.Column("is_active", sa.Boolean),
    )
    metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(
            programs.insert(),
            [
                {
                    "id": uuid.uuid4(),
                    "code": "BSCS",
                    "name": "Bachelor of Science in Computer Science",
                    "department": "Computer Science",
                    "college": None,
                    "total_units_required": 150,
                    "is_active": True,
                },
                {
                    "id": uuid.uuid4(),
                    "code": "BSIT",
                    "name": "Bachelor of Science in Information Technology",
                    "department": "Information Technology",
                    "college": "CCIS",
                    "total_units_required": 156,
                    "is_active": True,
                },
                # An existing row with the same code is left exactly as it is.
                {
                    "id": uuid.uuid4(),
                    "code": "BSA",
                    "name": "Renamed Accountancy",
                    "department": "Accountancy",
                    "college": "Somewhere Else",
                    "total_units_required": 100,
                    "is_active": False,
                },
            ],
        )
        _run_upgrade(connection)
        # Running it again changes nothing.
        _run_upgrade(connection)

        rows = {
            row["code"]: row
            for row in connection.execute(sa.select(programs)).mappings().all()
        }

    assert set(rows) == {
        "BSCS",
        "BSIT",
        "BSA",
        "BSBA-MM",
        "BSCE",
        "BSPSY",
        "BSED-ENG",
    }
    ccis = "College of Computer and Information Sciences"
    assert rows["BSCS"]["college"] == ccis
    assert rows["BSIT"]["college"] == ccis
    assert rows["BSA"]["name"] == "Renamed Accountancy"
    assert rows["BSA"]["college"] == "Somewhere Else"
    assert rows["BSA"]["is_active"] is False
    assert rows["BSCE"]["college"] == "College of Engineering"
    assert rows["BSCE"]["is_active"] is True
