"""Store student grade appeals with their evidence file (US-FORM-002).

Expand only: one new table, so the previous release keeps working against it.
A partial unique index allows at most one open (``PENDING_FACULTY`` or
``PENDING_CHAIR``) appeal per grade.

Revision ID: s6_form002_grade_appeals
Revises: f180_records_requests
"""

import sqlalchemy as sa
from alembic import op

revision = "s6_form002_grade_appeals"
down_revision = "f180_records_requests"
branch_labels = None
depends_on = None

OPEN_STATUS_SQL = "status IN ('PENDING_FACULTY', 'PENDING_CHAIR')"


def upgrade() -> None:
    op.create_table(
        "grade_appeals",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "student_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "section_id",
            sa.Uuid(),
            sa.ForeignKey("course_sections.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "grade_id",
            sa.Uuid(),
            sa.ForeignKey("student_grades.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "faculty_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("department", sa.String(length=100), nullable=True),
        sa.Column("college", sa.String(length=100), nullable=True),
        sa.Column("posted_mark", sa.String(length=10), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("evidence_content", sa.LargeBinary(), nullable=True),
        sa.Column("evidence_content_type", sa.String(length=32), nullable=False),
        sa.Column("evidence_size", sa.Integer(), nullable=False),
        sa.Column("evidence_sha256", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default="PENDING_FACULTY",
            nullable=False,
        ),
        sa.Column("remarks", sa.Text(), nullable=True),
        sa.Column(
            "decided_by",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("escalated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("idx_grade_appeals_student_id", "grade_appeals", ["student_id"])
    op.create_index("idx_grade_appeals_faculty_id", "grade_appeals", ["faculty_id"])
    op.create_index(
        "idx_grade_appeals_status_created", "grade_appeals", ["status", "created_at"]
    )
    op.create_index(
        "uq_grade_appeals_open_grade",
        "grade_appeals",
        ["grade_id"],
        unique=True,
        postgresql_where=sa.text(OPEN_STATUS_SQL),
    )


def downgrade() -> None:
    op.drop_index("uq_grade_appeals_open_grade", table_name="grade_appeals")
    op.drop_index("idx_grade_appeals_status_created", table_name="grade_appeals")
    op.drop_index("idx_grade_appeals_faculty_id", table_name="grade_appeals")
    op.drop_index("idx_grade_appeals_student_id", table_name="grade_appeals")
    op.drop_table("grade_appeals")
