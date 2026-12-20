"""Allow one primary emergency contact per student (US-STU-002, AC-STU-002.9).

A student left with several primaries keeps one and the rest are unmarked; no
contact is deleted. The table has no creation time, so the one kept is the one
the API already lists first (lowest id).

Expand only: the previous release keeps its own "one primary" rule and reads and
writes the same columns.

Revision ID: s6_primary_contact_unique
Revises: s6_shift_target_programs
"""

import sqlalchemy as sa
from alembic import op

revision = "s6_primary_contact_unique"
down_revision = "s6_shift_target_programs"
branch_labels = None
depends_on = None

INDEX = "uq_emergency_contacts_primary_per_user"

contacts = sa.table(
    "emergency_contacts",
    sa.column("id", sa.Uuid),
    sa.column("user_id", sa.Uuid),
    sa.column("is_primary", sa.Boolean),
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Writes wait, so no second primary can appear between the two steps.
        op.execute("LOCK TABLE emergency_contacts IN SHARE ROW EXCLUSIVE MODE")
    earlier = contacts.alias("earlier")
    bind.execute(
        contacts.update()
        .where(contacts.c.is_primary)
        .where(
            sa.exists().where(
                earlier.c.user_id == contacts.c.user_id,
                earlier.c.is_primary,
                earlier.c.id < contacts.c.id,
            )
        )
        .values(is_primary=False)
    )
    op.create_index(
        INDEX,
        "emergency_contacts",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_primary"),
        sqlite_where=sa.text("is_primary"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="emergency_contacts")
