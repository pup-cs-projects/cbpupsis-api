"""Add shift_requests table for US-FORM-004.

Revision ID: h204_shift_requests
Revises: m103_corrections_profile
"""

import sqlalchemy as sa
from alembic import op

revision = "h204_shift_requests"
down_revision = "m103_corrections_profile"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "shift_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("student_id", sa.Uuid(), nullable=False),
        sa.Column("current_program_id", sa.Uuid(), nullable=False),
        sa.Column("target_program_id", sa.Uuid(), nullable=False),
        sa.Column("previous_curriculum_id", sa.Uuid(), nullable=True),
        sa.Column("target_curriculum_id", sa.Uuid(), nullable=True),
        sa.Column("effective_term_id", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "state",
            sa.String(length=30),
            server_default="PENDING_RELEASE",
            nullable=False,
        ),
        sa.Column("released_by", sa.Uuid(), nullable=True),
        sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("release_remarks", sa.Text(), nullable=True),
        sa.Column("accepted_by", sa.Uuid(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("acceptance_remarks", sa.Text(), nullable=True),
        sa.Column("applied_by", sa.Uuid(), nullable=True),
        sa.Column("applied_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("apply_remarks", sa.Text(), nullable=True),
        sa.Column("rejected_by", sa.Uuid(), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_step", sa.String(length=30), nullable=True),
        sa.Column("rejection_remarks", sa.Text(), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_shift_requests_student_id", "shift_requests", ["student_id"])
    op.create_index(
        "ix_shift_requests_current_program_id",
        "shift_requests",
        ["current_program_id"],
    )
    op.create_index(
        "ix_shift_requests_target_program_id",
        "shift_requests",
        ["target_program_id"],
    )
    op.create_index("ix_shift_requests_state", "shift_requests", ["state"])
    op.create_index(
        "uq_shift_requests_open_student",
        "shift_requests",
        ["student_id"],
        unique=True,
        postgresql_where=sa.text(
            "state IN ('PENDING_RELEASE', 'PENDING_ACCEPTANCE', 'PENDING_REGISTRAR')"
        ),
        sqlite_where=sa.text(
            "state IN ('PENDING_RELEASE', 'PENDING_ACCEPTANCE', 'PENDING_REGISTRAR')"
        ),
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        roles = bind.scalars(
            sa.text("""
            SELECT grantee FROM information_schema.role_table_grants
            WHERE table_schema = 'public'
              AND table_name = 'student_profiles'
              AND privilege_type IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')
              AND grantee <> 'PUBLIC'
            GROUP BY grantee HAVING count(DISTINCT privilege_type) = 4
        """)
        )
        for role in roles:
            quoted = bind.dialect.identifier_preparer.quote_identifier(role)
            op.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE "
                f"ON TABLE shift_requests TO {quoted}"
            )


def downgrade() -> None:
    op.drop_index("uq_shift_requests_open_student", table_name="shift_requests")
    op.drop_index("ix_shift_requests_state", table_name="shift_requests")
    op.drop_index("ix_shift_requests_target_program_id", table_name="shift_requests")
    op.drop_index("ix_shift_requests_current_program_id", table_name="shift_requests")
    op.drop_index("ix_shift_requests_student_id", table_name="shift_requests")
    op.drop_table("shift_requests")
