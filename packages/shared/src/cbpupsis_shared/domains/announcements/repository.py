"""Data access for the announcements domain.

Only this module builds SQL or calls into the session for campus announcements.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_database.models.announcements import Announcement


async def list_active_announcements(
    db: AsyncSession, *, audience_role_ids: Select, limit: int = 10
) -> list[Announcement]:
    """Return published announcements open to an audience, pinned then newest.

    ``audience_role_ids`` is the subquery of role ids the reader holds. An
    announcement aimed at no role is for everyone.

    SQL::

        SELECT announcements.id, announcements.author_id,
               announcements.title, announcements.content,
               announcements.category, announcements.banner_image_url,
               announcements.target_role_id, announcements.is_pinned,
               announcements.is_published, announcements.published_at,
               announcements.expires_at, announcements.created_at
        FROM announcements
        WHERE announcements.is_published IS true
          AND announcements.published_at <= CURRENT_TIMESTAMP
          AND (announcements.expires_at IS NULL
               OR announcements.expires_at > CURRENT_TIMESTAMP)
          AND (announcements.target_role_id IS NULL
               OR announcements.target_role_id IN (:audience_role_ids))
        ORDER BY announcements.is_pinned DESC,
                 announcements.published_at DESC
        LIMIT :limit
    """
    now = datetime.now(UTC)
    stmt = (
        select(Announcement)
        .where(
            Announcement.is_published.is_(True),
            Announcement.published_at <= now,
            or_(Announcement.expires_at.is_(None), Announcement.expires_at > now),
            or_(
                Announcement.target_role_id.is_(None),
                Announcement.target_role_id.in_(audience_role_ids),
            ),
        )
        .order_by(Announcement.is_pinned.desc(), Announcement.published_at.desc())
        .limit(limit)
    )
    result = await db.scalars(stmt)
    return list(result)
