"""The routers the student app serves.

``items`` is the template's reference domain, kept here as the worked example of
an app-owned domain until the first student feature replaces it.
"""

from __future__ import annotations

from fastapi import Depends

from cbpupsis_api_student.domains.dashboard.router import (
    router as dashboard_router,
)
from cbpupsis_api_student.domains.google_calendar.router import (
    router as google_calendar_router,
)
from cbpupsis_api_student.domains.items.router import router as items_router
from cbpupsis_api_student.domains.payments.router import (
    public_router as payments_public_router,
)
from cbpupsis_api_student.domains.payments.router import router as payments_router
from cbpupsis_api_student.domains.petitions.router import router as petitions_router
from cbpupsis_api_student.domains.schedule.cor_router import (
    public_router as cor_public_router,
)
from cbpupsis_api_student.domains.schedule.cor_router import (
    router as cor_router,
)
from cbpupsis_api_student.domains.schedule.router import router as schedule_router
from cbpupsis_api_student.domains.student_account.router import (
    router as student_account_router,
)
from cbpupsis_api_student.domains.student_auth.dependencies import (
    require_student_session,
)
from cbpupsis_api_student.domains.student_auth.router import (
    router as student_auth_router,
)
from cbpupsis_api_student.domains.student_enrollment.router import (
    router as enrollment_router,
)
from cbpupsis_api_student.domains.student_evaluations.router import (
    router as evaluations_router,
)
from cbpupsis_api_student.domains.student_grade_appeals.router import (
    router as grade_appeals_router,
)
from cbpupsis_api_student.domains.student_grades.router import router as grades_router
from cbpupsis_api_student.domains.student_profile.router import (
    router as student_profile_router,
)
from cbpupsis_api_student.domains.student_standing.router import (
    router as student_standing_router,
)
from cbpupsis_shared.application import RouterMount
from cbpupsis_shared.domains.auth.dependencies import CurrentUser
from cbpupsis_shared.domains.iam.dependencies import require_permission
from cbpupsis_shared.domains.records_requests.router import (
    public_router as records_public_router,
)
from cbpupsis_shared.domains.records_requests.router import (
    student_router as records_student_router,
)
from cbpupsis_shared.domains.shift_requests.constants import CREATE_SHIFT_REQUEST
from cbpupsis_shared.domains.shift_requests.router import (
    build_student_router as build_shift_requests_student_router,
)
from cbpupsis_shared.routes import COMMON_MOUNTS


async def _shift_request_student(
    user: CurrentUser = Depends(require_student_session),
    _authorized: CurrentUser = Depends(require_permission(CREATE_SHIFT_REQUEST)),
) -> CurrentUser:
    return user


STUDENT_AUTH = RouterMount(student_auth_router, "/auth/student", "student-auth")
STUDENT_PROFILE = RouterMount(
    student_profile_router, "/student/profile", "student-profile"
)
STUDENT_DASHBOARD = RouterMount(dashboard_router, "/student", "student-dashboard")
ITEMS = RouterMount(items_router, "/items", "items")
GRADES = RouterMount(grades_router, "/student", "student-grades")
ENROLLMENT = RouterMount(enrollment_router, "/student/enrollment", "student-enrollment")
EVALUATIONS = RouterMount(
    evaluations_router, "/student/evaluations", "student-evaluations"
)

SCHEDULE = RouterMount(schedule_router, "/student/schedule", "student-schedule")

GOOGLE_CALENDAR = RouterMount(
    google_calendar_router, "/student/schedule/google-calendar", "google-calendar"
)
PAYMENTS = RouterMount(payments_router, "/student/payments", "student-payments")
PAYMENT_WEBHOOKS = RouterMount(
    payments_public_router, "/public/payments", "payment-webhooks"
)
RECORDS_REQUESTS = RouterMount(
    records_student_router, "/student/records-requests", "student-records-requests"
)
PUBLIC_RECORDS_VERIFY = RouterMount(
    records_public_router, "/public/records", "public-records"
)
SHIFT_REQUESTS = RouterMount(
    build_shift_requests_student_router(_shift_request_student),
    "/student/shift-requests",
    "student-shift-requests",
)

MOUNTS: tuple[RouterMount, ...] = (
    *COMMON_MOUNTS,
    STUDENT_AUTH,
    STUDENT_PROFILE,
    RouterMount(student_account_router, "/student", "student-account"),
    STUDENT_DASHBOARD,
    ITEMS,
    GRADES,
    RouterMount(student_standing_router, "/student", "student-standing"),
    RouterMount(grade_appeals_router, "/student", "student-grade-appeals"),
    RouterMount(petitions_router, "/student", "student-petitions"),
    ENROLLMENT,
    EVALUATIONS,
    SCHEDULE,
    GOOGLE_CALENDAR,
    PAYMENTS,
    PAYMENT_WEBHOOKS,
    RECORDS_REQUESTS,
    PUBLIC_RECORDS_VERIFY,
    SHIFT_REQUESTS,
    RouterMount(cor_router, "", "student-certificate"),
    RouterMount(cor_public_router, "", "public-certificate"),
)
