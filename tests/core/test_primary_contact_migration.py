"""The one-primary migration unmarks extra primaries and deletes no contact."""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "packages"
    / "migrations"
    / "versions"
    / "s6_primary_contact_unique.py"
)


def _run(connection: sa.Connection, step: str) -> None:
    spec = importlib.util.spec_from_file_location("s6_primary_contact", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(module, step)()


def test_keeps_one_primary_per_student_and_every_contact() -> None:
    engine = sa.create_engine("sqlite://")
    contacts = sa.Table(
        "emergency_contacts",
        sa.MetaData(),
        sa.Column("id", sa.Uuid, primary_key=True),
        sa.Column("user_id", sa.Uuid),
        sa.Column("is_primary", sa.Boolean),
    )
    contacts.metadata.create_all(engine)
    several, single, none = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    ids = [uuid.UUID(int=n) for n in range(1, 7)]
    rows = [
        (ids[2], several, True),
        (ids[1], several, True),
        (ids[0], several, False),
        (ids[3], several, True),
        (ids[4], single, True),
        (ids[5], none, False),
    ]
    with engine.begin() as connection:
        connection.execute(
            contacts.insert(),
            [{"id": i, "user_id": u, "is_primary": p} for i, u, p in rows],
        )
        _run(connection, "upgrade")
        kept = connection.execute(sa.select(contacts)).all()
        assert len(kept) == len(rows)
        assert {row.id for row in kept if row.is_primary} == {ids[1], ids[4]}

    duplicate = contacts.insert().values(
        id=uuid.uuid4(), user_id=single, is_primary=True
    )
    with pytest.raises(sa.exc.IntegrityError), engine.begin() as connection:
        connection.execute(duplicate)
    with engine.begin() as connection:
        _run(connection, "downgrade")
        connection.execute(duplicate)
