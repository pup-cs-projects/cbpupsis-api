"""Store the late enrollment start and final exams start on each term (US-ACAD-003).

Expand only: two nullable columns on ``academic_terms``, so the previous release
keeps working against it. Holidays stay in ``academic_events`` and extension
reasons in the audit trail, so no new table is needed.

Revision ID: s6_acad003_calendar
Revises: s6_dashboard_activity_idx
"""

import sqlalchemy as sa
from alembic import op

revision = "s6_acad003_calendar"
down_revision = "s6_dashboard_activity_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "academic_terms",
        sa.Column("late_enrollment_start", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "academic_terms",
        sa.Column("final_exams_start", sa.Date(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("academic_terms", "final_exams_start")
    op.drop_column("academic_terms", "late_enrollment_start")
