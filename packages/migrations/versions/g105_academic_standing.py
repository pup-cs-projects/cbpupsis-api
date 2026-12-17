"""Add academic_standing table, open-appeal uniqueness index, appeal default.

Revision ID: g105_academic_standing
Revises: m103_corrections_profile
"""

import sqlalchemy as sa
from alembic import op

revision = "g105_academic_standing"
down_revision = "m103_corrections_profile"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "academic_standing",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "student_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "academic_term_id",
            sa.Uuid(),
            sa.ForeignKey("academic_terms.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "standing",
            sa.String(length=50),
            server_default="Good Standing",
            nullable=False,
        ),
        sa.Column(
            "unit_reduction",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
        sa.Column(
            "deficiency_percentage",
            sa.Numeric(precision=5, scale=2),
            server_default="0.00",
            nullable=False,
        ),
        sa.Column("consequence", sa.Text(), nullable=False),
        sa.Column(
            "computed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "student_id",
            "academic_term_id",
            name="uq_academic_standing_student_term",
        ),
    )
    op.create_index(
        "idx_academic_standing_student_computed",
        "academic_standing",
        ["student_id", "computed_at"],
    )
    op.create_index(
        "idx_academic_standing_term",
        "academic_standing",
        ["academic_term_id"],
    )
    # The appeal model files new appeals as PENDING_REVIEW; align the column
    # default left over from the initial schema ('SUBMITTED').
    op.alter_column(
        "academic_standing_appeals",
        "status",
        existing_type=sa.String(length=30),
        server_default="PENDING_REVIEW",
        existing_nullable=False,
    )
    op.create_index(
        "uq_standing_appeals_open_student_term",
        "academic_standing_appeals",
        ["student_id", "academic_term_id"],
        unique=True,
        postgresql_where=sa.text("status = 'PENDING_REVIEW'"),
        sqlite_where=sa.text("status = 'PENDING_REVIEW'"),
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        roles = bind.scalars(
            sa.text("""
            SELECT grantee FROM information_schema.role_table_grants
            WHERE table_schema = 'public'
              AND table_name = 'academic_standing_appeals'
              AND privilege_type IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')
              AND grantee <> 'PUBLIC'
            GROUP BY grantee HAVING count(DISTINCT privilege_type) = 4
        """)
        )
        for role in roles:
            quoted = bind.dialect.identifier_preparer.quote_identifier(role)
            op.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE "
                f"ON TABLE academic_standing TO {quoted}"
            )


def downgrade() -> None:
    op.drop_index(
        "uq_standing_appeals_open_student_term",
        table_name="academic_standing_appeals",
    )
    op.alter_column(
        "academic_standing_appeals",
        "status",
        existing_type=sa.String(length=30),
        server_default="SUBMITTED",
        existing_nullable=False,
    )
    op.drop_index("idx_academic_standing_term", table_name="academic_standing")
    op.drop_index(
        "idx_academic_standing_student_computed", table_name="academic_standing"
    )
    op.drop_table("academic_standing")
