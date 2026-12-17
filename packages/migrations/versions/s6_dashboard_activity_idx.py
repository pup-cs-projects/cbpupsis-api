"""Index auth_audit_logs for the student dashboard's recent activity (#338).

The dashboard reads a student's newest sign-in attempts by ``user_id`` and by
``attempted_id`` (the typed student number). Neither column was indexed, so the
5,000-student load test (#155) found a sequential scan of the default
partition on every request. Each index leads with the lookup key and ends with
``created_at``, so a backward index scan returns the newest rows and stops at
the limit.

``auth_audit_logs`` is partitioned: an index created on the parent is created
on every partition, present and future. ``CONCURRENTLY`` is not allowed on a
partitioned parent, so the build briefly blocks inserts (sign-in attempts)
while it runs; at current table sizes that is seconds.

Expand only: two new indexes, nothing the previous release depends on changes.

Revision ID: s6_dashboard_activity_idx
Revises: a110_backup_jobs
"""

from alembic import op

revision = "s6_dashboard_activity_idx"
down_revision = "a110_backup_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_auth_audit_logs_user_created "
        "ON auth_audit_logs (user_id, created_at)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_auth_audit_logs_attempted_created "
        "ON auth_audit_logs (attempted_id, created_at)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_auth_audit_logs_attempted_created")
    op.execute("DROP INDEX IF EXISTS ix_auth_audit_logs_user_created")
