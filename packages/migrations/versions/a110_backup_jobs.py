"""Track restore progress and backup or restore job runs (US-ADM-001).

Expand only: four nullable or defaulted columns on ``system_backups`` and a new
``backup_job_runs`` table, so the previous release keeps working against it.

Revision ID: a110_backup_jobs
Revises: h109_faculty_evaluations
"""

import sqlalchemy as sa
from alembic import op

revision = "a110_backup_jobs"
down_revision = "h109_faculty_evaluations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "system_backups",
        sa.Column("restore_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "system_backups",
        sa.Column(
            "restore_progress", sa.Integer(), server_default="0", nullable=False
        ),
    )
    op.add_column(
        "system_backups",
        sa.Column("restore_error", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "system_backups",
        sa.Column("restore_target", sa.String(length=255), nullable=True),
    )

    op.create_table(
        "backup_job_runs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("run_key", sa.String(length=255), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column(
            "status", sa.String(length=20), server_default="running", nullable=False
        ),
        sa.Column(
            "backup_id",
            sa.Uuid(),
            sa.ForeignKey("system_backups.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("error", sa.String(length=255), nullable=True),
        sa.Column("alerted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "started_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("run_key", name="uq_backup_job_runs_run_key"),
    )
    op.create_index(
        "idx_fk_backup_job_runs_backup_id", "backup_job_runs", ["backup_id"]
    )

    # The runtime role gets the same rights on the new table that it already
    # holds on system_backups.
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        roles = bind.scalars(
            sa.text("""
            SELECT grantee FROM information_schema.role_table_grants
            WHERE table_schema = 'public'
              AND table_name = 'system_backups'
              AND privilege_type IN ('SELECT', 'INSERT', 'UPDATE', 'DELETE')
              AND grantee <> 'PUBLIC'
            GROUP BY grantee HAVING count(DISTINCT privilege_type) = 4
        """)
        )
        for role in roles:
            quoted = bind.dialect.identifier_preparer.quote_identifier(role)
            op.execute(
                "GRANT SELECT, INSERT, UPDATE, DELETE "
                f"ON TABLE backup_job_runs TO {quoted}"
            )


def downgrade() -> None:
    op.drop_index("idx_fk_backup_job_runs_backup_id", table_name="backup_job_runs")
    op.drop_table("backup_job_runs")
    op.drop_column("system_backups", "restore_target")
    op.drop_column("system_backups", "restore_error")
    op.drop_column("system_backups", "restore_progress")
    op.drop_column("system_backups", "restore_started_at")
