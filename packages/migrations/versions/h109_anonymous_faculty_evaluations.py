"""Store faculty evaluation answers apart from the student (US-FORM-001).

The answers row keeps only the section, the ratings, the comment, and the day.
The faculty and period columns go (both follow from the section), the exact
submission time becomes a date, and the "evaluated" mark loses its timestamp,
so no column, key, or time can tie a mark to an answer (AC-FORM-001.3). Both
tables switch their key default from the time-ordered ``gen_uuid_v7()`` to the
random ``gen_random_uuid()`` so row ids cannot reveal submission order either.
The mark becomes unique per student and section, so a reopened period cannot
take a second evaluation.

No code read or wrote these tables before this revision, so dropping the
unused columns breaks no running release.

Revision ID: h109_faculty_evaluations
Revises: g105_academic_standing
"""

import sqlalchemy as sa
from alembic import op

revision = "h109_faculty_evaluations"
down_revision = "g105_academic_standing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "faculty_evaluations", sa.Column("submitted_on", sa.Date(), nullable=True)
    )
    op.execute(
        sa.text(
            "UPDATE faculty_evaluations "
            "SET submitted_on = CAST(submitted_at_coarsened AS DATE)"
        )
    )
    op.alter_column("faculty_evaluations", "submitted_on", nullable=False)
    op.drop_index(
        "idx_fk_faculty_evaluations_faculty_id", table_name="faculty_evaluations"
    )
    op.drop_column("faculty_evaluations", "faculty_id")
    op.drop_column("faculty_evaluations", "evaluation_period_id")
    op.drop_column("faculty_evaluations", "submitted_at_coarsened")

    op.drop_column("faculty_evaluation_tags", "created_at")
    op.drop_constraint(
        "uq_faculty_eval_tag", "faculty_evaluation_tags", type_="unique"
    )
    op.create_unique_constraint(
        "uq_faculty_eval_tag_student_section",
        "faculty_evaluation_tags",
        ["student_id", "section_id"],
    )

    if op.get_bind().dialect.name == "postgresql":
        for table in ("faculty_evaluations", "faculty_evaluation_tags"):
            op.alter_column(
                table, "id", server_default=sa.text("gen_random_uuid()")
            )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        for table in ("faculty_evaluations", "faculty_evaluation_tags"):
            op.alter_column(table, "id", server_default=sa.text("gen_uuid_v7()"))

    op.drop_constraint(
        "uq_faculty_eval_tag_student_section",
        "faculty_evaluation_tags",
        type_="unique",
    )
    op.create_unique_constraint(
        "uq_faculty_eval_tag",
        "faculty_evaluation_tags",
        ["student_id", "section_id", "evaluation_period_id"],
    )
    op.add_column(
        "faculty_evaluation_tags",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("clock_timestamp()"),
            nullable=False,
        ),
    )

    # The dropped answer columns cannot be recovered exactly: the faculty comes
    # back from the section, the time from the day, and the period stays null.
    op.add_column(
        "faculty_evaluations",
        sa.Column(
            "submitted_at_coarsened", sa.DateTime(timezone=True), nullable=True
        ),
    )
    op.add_column(
        "faculty_evaluations",
        sa.Column(
            "evaluation_period_id",
            sa.Uuid(),
            sa.ForeignKey("faculty_evaluation_periods.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.add_column(
        "faculty_evaluations",
        sa.Column(
            "faculty_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=True,
        ),
    )
    op.execute(
        sa.text(
            "UPDATE faculty_evaluations SET "
            "submitted_at_coarsened = CAST(submitted_on AS TIMESTAMP), "
            "faculty_id = (SELECT faculty_id FROM course_sections "
            "WHERE course_sections.id = faculty_evaluations.section_id)"
        )
    )
    op.alter_column("faculty_evaluations", "submitted_at_coarsened", nullable=False)
    op.create_index(
        "idx_fk_faculty_evaluations_faculty_id",
        "faculty_evaluations",
        ["faculty_id"],
        unique=False,
    )
    op.drop_column("faculty_evaluations", "submitted_on")
