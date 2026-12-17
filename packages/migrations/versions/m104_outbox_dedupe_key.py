"""Add a business dedupe key to outbox messages (US-ADM-004).

Add-only: a nullable column and a unique index. Existing rows keep NULL, which
the unique index does not constrain, so no backfill is needed.

Revision ID: m104_outbox_dedupe_key
Revises: s6_form002_grade_appeals
"""

import sqlalchemy as sa
from alembic import op

revision = "m104_outbox_dedupe_key"
down_revision = "s6_form002_grade_appeals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "outbox_messages",
        sa.Column("dedupe_key", sa.String(length=200), nullable=True),
    )
    op.create_index(
        "uq_outbox_messages_dedupe_key",
        "outbox_messages",
        ["dedupe_key"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_outbox_messages_dedupe_key", table_name="outbox_messages")
    op.drop_column("outbox_messages", "dedupe_key")
