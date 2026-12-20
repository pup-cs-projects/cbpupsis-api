"""Student landing dashboard rules (FR-002 / US-STU-001).

Assembles the single aggregate dashboard payload for the authenticated student:
identity block, academic term context, financial & academic holds, scholastic
standing, enrollment summary with dynamically computed load ceiling, upcoming
deadlines and periods, announcements, events, and recent activity.

**Nothing here is made up.** A panel whose read fails with an ``AppError``, the
kernel's base for expected failures, is named in ``panel_errors`` and the rest of
the page still renders. Any other exception is a bug and answers 500: turned
into a fallback value it would tell a student something untrue.

The student comes only from the session, so one student's dashboard cannot be
requested by another (BR-AUTH-005).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Awaitable
from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from cbpupsis_api_student.domains.dashboard.constants import (
    ACTIVITY_LIMIT_ERROR_MESSAGE,
    ANNOUNCEMENT_LIMIT_ERROR_MESSAGE,
    DASHBOARD_LIMIT_MAX,
    DASHBOARD_LIMIT_MIN,
    DEFAULT_LIMIT,
    EMPTY_ANNOUNCEMENTS,
    EMPTY_CURRENT_TERM,
    EMPTY_ENROLLMENT_NO_LOAD,
    EMPTY_ENROLLMENT_NO_TERM,
    EMPTY_EVENTS,
    EMPTY_RECENT_ACTIVITY,
    EVENT_LIMIT_ERROR_MESSAGE,
    PANEL_ERRORS,
    YEAR_FORMAT_ERROR_MESSAGE,
    YEAR_PATTERN,
)
from cbpupsis_api_student.domains.dashboard.exceptions import (
    InvalidInputError,
    PanelSourceUnavailableError,
    StudentRecordMissingError,
)
from cbpupsis_api_student.domains.dashboard.schemas import (
    EmptyStatesRead,
    StudentDashboardData,
    StudentDashboardResponse,
    StudentIdentityRead,
)
from cbpupsis_core.exceptions import AppError
from cbpupsis_shared.domains.academic_standing import (
    client as academic_standing_client,
)
from cbpupsis_shared.domains.academics import client as academics_client
from cbpupsis_shared.domains.academics.schemas import (
    AcademicEventRead,
    AcademicPeriodRead,
    AcademicTermRead,
)
from cbpupsis_shared.domains.announcements import client as announcements_client
from cbpupsis_shared.domains.audit import client as audit_client
from cbpupsis_shared.domains.auth.constants import ROLE_STUDENT
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.billing import client as billing_client
from cbpupsis_shared.domains.billing.schemas import HoldRead
from cbpupsis_shared.domains.curriculum import client as curriculum_client
from cbpupsis_shared.domains.enrollment import client as enrollment_client
from cbpupsis_shared.domains.enrollment.schemas import EnrollmentSummaryRead
from cbpupsis_shared.domains.grading.schemas import ScholasticStandingRead
from cbpupsis_shared.domains.users import client as users_client
from cbpupsis_shared.domains.users.schemas import StudentProfileRead

logger = logging.getLogger(__name__)


def _validate_dashboard_query(
    *,
    announcement_limit: int,
    event_limit: int,
    activity_limit: int,
    year: str | None,
) -> None:
    """Validate query limits and format rules per FR-002."""
    if not (DASHBOARD_LIMIT_MIN <= announcement_limit <= DASHBOARD_LIMIT_MAX):
        raise InvalidInputError(ANNOUNCEMENT_LIMIT_ERROR_MESSAGE)
    if not (DASHBOARD_LIMIT_MIN <= event_limit <= DASHBOARD_LIMIT_MAX):
        raise InvalidInputError(EVENT_LIMIT_ERROR_MESSAGE)
    if not (DASHBOARD_LIMIT_MIN <= activity_limit <= DASHBOARD_LIMIT_MAX):
        raise InvalidInputError(ACTIVITY_LIMIT_ERROR_MESSAGE)
    if year is not None and not YEAR_PATTERN.match(year):
        raise InvalidInputError(YEAR_FORMAT_ERROR_MESSAGE)


class _Panels:
    """Reads panels one by one, recording the ones that failed as expected."""

    def __init__(self) -> None:
        self.errors: dict[str, str] = {}

    async def read[T](self, name: str, panel: Awaitable[T]) -> T | None:
        """Return the panel, or ``None`` with its error recorded."""
        try:
            return await panel
        except AppError as exc:
            logger.warning(
                "dashboard.panel_failed",
                extra={"panel": name, "failure_type": type(exc).__name__},
            )
            self.errors[name] = PANEL_ERRORS[name]
            return None


async def _read_profile(db: AsyncSession, user_id: uuid.UUID) -> StudentProfileRead:
    profile = await users_client.get_student_profile(db, user_id)
    if profile is None:
        raise StudentRecordMissingError
    return profile


async def _read_identity(
    db: AsyncSession, *, user: CurrentUser, profile: StudentProfileRead
) -> StudentIdentityRead:
    program = await curriculum_client.get_program(db, profile.program_id)
    return StudentIdentityRead(
        student_number=profile.student_number,
        name=user.display_name or profile.student_number,
        programme=program.name if program else None,
        year_level=profile.year_level,
        enrollment_status=profile.enrollment_status.upper(),
        avatar_url=user.avatar_url,
    )


async def _read_terms(
    db: AsyncSession, *, year: str | None, semester: str | None
) -> tuple[AcademicTermRead | None, uuid.UUID | None]:
    """Return the term to show and the id of the current term.

    The holds panel needs the current term even when another term is
    requested; it is read once here rather than again inside billing.
    """
    requested = (
        await academics_client.get_term(db, year, semester)
        if year and semester
        else None
    )
    current = await academics_client.get_current_term(db)
    return requested or current, current.id if current else None


async def _read_holds(
    db: AsyncSession,
    *,
    profile: StudentProfileRead | None,
    terms_known: bool,
    current_term_id: uuid.UUID | None,
) -> list[HoldRead]:
    # Without either input the amounts or the academic hold could be wrong.
    if profile is None or not terms_known:
        raise PanelSourceUnavailableError
    # Read-only: a GET must not lock the billing account or stage writes it
    # never commits (#338). Same holds and amounts as the reconciling read.
    return await billing_client.get_student_holds_read_only(
        db,
        student_id=profile.user_id,
        profile=profile,
        current_term_id=current_term_id,
    )


async def _read_enrollment(
    db: AsyncSession,
    *,
    profile: StudentProfileRead | None,
    term: AcademicTermRead,
    standing: ScholasticStandingRead | None,
) -> EnrollmentSummaryRead:
    # The unit ceiling is computed from all three; without one it is unknown.
    if profile is None or standing is None:
        raise PanelSourceUnavailableError
    load = await curriculum_client.get_prescribed_load(
        db,
        curriculum_id=profile.curriculum_id,
        year_level=profile.year_level,
        semester=term.semester,
    )
    return await enrollment_client.get_enrollment_summary(
        db,
        student_id=profile.user_id,
        academic_term_id=term.id,
        # Zero is how the curriculum domain reports "no load on record", the same
        # reading enrollment eligibility takes of it.
        prescribed_load=load if load > 0 else None,
        standing_reduction=Decimal(str(standing.unit_reduction)),
    )


async def _read_periods(term: AcademicTermRead | None) -> list[AcademicPeriodRead]:
    return academics_client.get_term_periods(term) if term else []


async def _read_events(
    db: AsyncSession, *, term: AcademicTermRead | None, limit: int
) -> list[AcademicEventRead]:
    if term is None:
        return []
    return await academics_client.list_upcoming_events(db, term.id, limit=limit)


def _enrollment_empty_state(
    term: AcademicTermRead | None, enrollment: EnrollmentSummaryRead | None
) -> str | None:
    if term is None:
        return EMPTY_ENROLLMENT_NO_TERM
    if enrollment is not None and enrollment.prescribed_load is None:
        return EMPTY_ENROLLMENT_NO_LOAD
    return None


async def get_dashboard(
    db: AsyncSession,
    *,
    user: CurrentUser,
    semester: str | None = None,
    year: str | None = None,
    announcement_limit: int = DEFAULT_LIMIT,
    event_limit: int = DEFAULT_LIMIT,
    activity_limit: int = DEFAULT_LIMIT,
) -> StudentDashboardResponse:
    """Assemble single aggregate dashboard payload for the authenticated student.

    Issues a fixed, bounded query set that never fans out per course, term, or activity.
    A panel that fails as expected is reported in ``panel_errors``; an unexpected
    exception propagates.
    """
    _validate_dashboard_query(
        announcement_limit=announcement_limit,
        event_limit=event_limit,
        activity_limit=activity_limit,
        year=year,
    )

    panels = _Panels()
    profile = await panels.read("student", _read_profile(db, user.id))
    student = None
    if profile is not None:
        student = await panels.read(
            "student", _read_identity(db, user=user, profile=profile)
        )

    terms = await panels.read(
        "current_term", _read_terms(db, year=year, semester=semester)
    )
    term, current_term_id = terms or (None, None)
    holds = await panels.read(
        "holds",
        _read_holds(
            db,
            profile=profile,
            terms_known=terms is not None,
            current_term_id=current_term_id,
        ),
    )
    standing = await panels.read(
        "standing",
        academic_standing_client.get_student_scholastic_standing(db, user.id),
    )

    enrollment = periods = events = None
    if terms is None:
        # What these show depends on the term that could not be read.
        for name in ("enrollment", "periods", "events"):
            panels.errors[name] = PANEL_ERRORS[name]
    else:
        if term is not None:
            enrollment = await panels.read(
                "enrollment",
                _read_enrollment(db, profile=profile, term=term, standing=standing),
            )
        periods = await panels.read("periods", _read_periods(term))
        events = await panels.read(
            "events", _read_events(db, term=term, limit=event_limit)
        )
    announcements = await panels.read(
        "announcements",
        announcements_client.list_active_announcements(
            db, audience=ROLE_STUDENT, limit=announcement_limit
        ),
    )
    recent_activity = await panels.read(
        "recent_activity",
        audit_client.list_student_recent_activity(
            db,
            user_id=user.id,
            student_number=profile.student_number if profile else "",
            limit=activity_limit,
        ),
    )

    # ``== []`` is deliberate: a panel that failed is None, and is not "empty".
    empty_states = EmptyStatesRead(
        announcements=EMPTY_ANNOUNCEMENTS if announcements == [] else None,
        events=EMPTY_EVENTS if events == [] else None,
        recent_activity=EMPTY_RECENT_ACTIVITY if recent_activity == [] else None,
        current_term=EMPTY_CURRENT_TERM if terms is not None and not term else None,
        enrollment=(
            _enrollment_empty_state(term, enrollment) if terms is not None else None
        ),
    )
    return StudentDashboardResponse(
        data=StudentDashboardData(
            student=student,
            current_term=term,
            holds=holds,
            standing=standing,
            enrollment=enrollment,
            periods=periods or [],
            announcements=announcements or [],
            events=events or [],
            recent_activity=recent_activity or [],
            empty_states=empty_states,
            panel_errors=panels.errors,
        )
    )
