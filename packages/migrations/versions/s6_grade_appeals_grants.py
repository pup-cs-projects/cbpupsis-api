"""Grant the runtime roles access to grade_appeals (US-FORM-002).

``s6_form002_grade_appeals`` created the table without the runtime ACL grants
every other new table gets, so the staging Lambdas failed their runtime
database check after the Sprint 6 deploy. This grants the same four
privileges to each role that holds them on ``student_profiles``, the pattern
``h204_shift_requests`` and ``f180_records_requests`` use.

Expand only: a grant, nothing the previous release depends on changes.

Revision ID: s6_grade_appeals_grants
Revises: m104_outbox_dedupe_key
"""

import sqlalchemy as sa
from alembic import op

revision = "s6_grade_appeals_grants"
down_revision = "m104_outbox_dedupe_key"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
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
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE grade_appeals TO {quoted}"
        )


def downgrade() -> None:
    # The grants go away with the table when s6_form002_grade_appeals is
    # downgraded; revoking here would break a runtime that still uses it.
    pass
