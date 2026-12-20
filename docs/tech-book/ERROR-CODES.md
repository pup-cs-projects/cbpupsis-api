# Error codes

<!--
The registry of every error this API returns. It is a contract: the frontend
renders these messages and branches on these statuses, so an undocumented error
is a broken contract even when the code works.

Add the row in the same commit as the code that raises it.
-->

| | |
|---|---|
| **Last updated** | 2026-12-17 |
| **Source** | `cbpupsis_core/exceptions.py`, `cbpupsis_core/middleware/rate_limit.py` (in `packages/core`), and each domain's `exceptions.py`: `auth`, `users`, `iam`, `notifications`, `curriculum`, `sections`, `grading`, `enrollment`, `evaluations`, `academic_calendar`, `grade_appeals`, `shift_requests`, and `records_requests` in `packages/shared`; `items`, `student_profile`, and `petitions` in `apps/api-student`; `admin_auth`, `superadmin_ops`, and `user_import` in `apps/api-admin`. The `student_auth` and `faculty_auth` domains raise the shared `auth` classes and add none of their own. |

## Faculty evaluation (US-FORM-001)

| HTTP | Code | Meaning |
|---|---|---|
| 403 | `EVALUATION_PERIOD_CLOSED` | Submitting an evaluation while no active period in `faculty_evaluation_periods` is open for the section's term. `opensAt` and `closesAt` name the period that applies (the next one, else the last one), or are null when the term has none. Nothing is stored. |
| 409 | `EVALUATION_ALREADY_SUBMITTED` | The student already evaluated this section. Nothing is stored. |
| 404 | `RESOURCE_NOT_FOUND` | Existing shared code: the student is not enrolled in the section, the faculty member does not teach it, or it is outside a Chair's department or a Dean's college. |

Registrar and Finance hold no `ReadAllFacultyEvaluation`, so the admin results endpoint
answers them 403 `AUTH_INSUFFICIENT_ROLE`. Session and MFA contracts also apply.

## Shift requests (US-FORM-004)

| HTTP | Code | Meaning |
|---|---|---|
| 409 | `SHIFT_HOLD_OPEN` | The student has one or more unresolved holds blocking a shift filing. `details.holds` lists the open holds. |
| 409 | `SHIFT_REQUEST_ALREADY_OPEN` | The student already has an open shift request (`PENDING_RELEASE`, `PENDING_ACCEPTANCE`, or `PENDING_REGISTRAR`). `details` includes `requestId` and `state`. |
| 409 | `SHIFT_TARGET_CURRICULUM_MISSING` | The Registrar applied a shift to a program with no active curriculum. Nothing is saved; publish a curriculum, then apply again. `details` includes `targetProgramCode`. |
| 409 | `APPROVAL_OUT_OF_ORDER` | Decision attempted at the wrong workflow step or by a Dean outside that step's college. |
| 409 | `REQUEST_ALREADY_DECIDED` | Decision attempted on an already applied or rejected shift request. |
| 422 | `DECISION_REMARKS_REQUIRED` | Rejection attempted without non-blank remarks. |
| 404 | `RESOURCE_NOT_FOUND` | Unknown target program, another student's shift request, or a request outside the Dean's college scope. |
| 403 | `AUTH_INSUFFICIENT_ROLE` | Missing `ReadShiftRequest` / `DecideShiftRequest`, Chair attempting a `PATCH`, Registrar attempting `RELEASE` or `ACCEPT`, or student calling admin shift routes. |

## Petitions list (US-FORM-003)

| HTTP | Code | Meaning |
|---|---|---|
| 400 | `INVALID_INPUT` | `GET /api/v1/student/petitions` got an unknown `kind` or `status`, a `limit` outside 1 to 50, or a negative `offset`. Returns `field`, and `allowed` for `kind` and `status`. A kind whose owning domain is not on `dev` yet is unknown. |

The list answers only the caller's own requests, so it has no 404. Missing
`ReadOwnPetition` is the standard 403 missing-permission response.

## Grade appeals (US-FORM-002)

| HTTP | Code | Meaning |
|---|---|---|
| 404 | `RESOURCE_NOT_FOUND` | Existing shared code: the section has no posted final grade of the caller's, the appeal belongs to another student, the faculty member is not the faculty of record, or the appeal is not escalated or is outside the admin's department or college. The evidence downloads (`GET /api/v1/faculty/grade-appeals/{appealId}/evidence` and the same path under `/admin`) answer it for the same cases. Nothing is saved. |
| 413 | `FILE_TOO_LARGE` | The evidence file is over 5 MB. Returns `field: "file"`, `acceptedFormats`, and `maxBytes`. Nothing is saved. |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | The evidence content is not a valid PDF, JPEG, or PNG (the file name and declared type are ignored). Same extra fields as above. Nothing is saved. |
| 422 | `VALIDATION_ERROR` | The reason is empty or over 4000 characters. Returns `field: "reason"`. Nothing is saved. |
| 409 | `GRADE_APPEAL_ALREADY_OPEN` | An appeal for the same grade is still `PENDING_FACULTY` or `PENDING_CHAIR`. Returns `appealId` of the open appeal. |
| 409 | `REQUEST_ALREADY_DECIDED` | The appeal is already approved or rejected, or (for the faculty member) it was already escalated to the Chair. |
| 422 | `DECISION_REMARKS_REQUIRED` | A faculty member or Chair rejected an appeal without nonblank remarks. |
| 403 | `AUTH_INSUFFICIENT_ROLE` | Existing shared code: a Dean or Registrar attempted `PATCH /api/v1/admin/grade-appeals/{appealId}`, or an admin position without `ReadGradeAppeal` opened the list. |

## Correction of Entry (US-FAC-002)

| HTTP | Code | Meaning |
|---|---|---|
| 403 | `CORRECTION_WINDOW_CLOSED` | Filing after the configured actual regular-semester deadline; `windowClosedAt` is returned. |
| 403 | `APPROVAL_SAME_ACTOR` | The filer or a previous actor attempted another step. |
| 409 | `APPROVAL_OUT_OF_ORDER` | Wrong position/action for the current pending step, or a terminal request. |
| 409 | `VERSION_CONFLICT` | Stale correction version or changed source grade; no mutation applied. |
| 422 | `DECISION_REMARKS_REQUIRED` | Rejection requires nonblank remarks. |
| 413 | `FILE_TOO_LARGE` | Grading sheet exceeds 10 MiB. |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Actual document content is not a valid PDF, JPEG, or PNG. |
| 503 | `GRADE_RECORD_UNAVAILABLE` | Required calendar/source record is unavailable; no fixed-day window is substituted. |

Existing session/MFA, permission, opaque 404, and validation contracts also apply.
See [GRADE-CORRECTIONS.md](GRADE-CORRECTIONS.md).

## Certificate of Registration (US-ENRL-003)

| HTTP | Code | Meaning |
|---|---|---|
| 409 | `COR_NOT_ENROLLED` | No session-owned term enrollment; no certificate or assessment. |
| 409 | `COR_ENROLLMENT_NOT_FINAL` | Not issued/final; `details.unmet` lists `HOLD`, `PREREQUISITE_VIOLATION`, and/or `NO_ASSESSMENT` when known. |
| 404 | `RESOURCE_NOT_FOUND` | Unknown/malformed public verification token or inaccessible identity. |
| 429 | `rate_limited` | More than ten public checks per minute per IP, across all token URLs. |
| 503 | `SERVICE_UNAVAILABLE` | COR dependency, encryption, source consistency or buffered renderer unavailable; no partial attachment. |

Existing session/permission errors are unchanged. All COR/assessment/verification
responses are non-cacheable. See [CERTIFICATE.md](CERTIFICATE.md) for contracts,
provisional finance policy, key provisioning and unresolved integration gates.

## Student academic records (US-STU-004)

| HTTP | Code | Meaning |
|---|---|---|
| 503 | `GRADE_RECORD_UNAVAILABLE` | Inconsistent source record, unavailable PDF renderer, or export deadline exceeded. No partial academic result or private diagnostic is returned. |
| 404 | `RESOURCE_NOT_FOUND` | Existing shared code: foreign/missing student identifier, missing owner profile, or a non-student session on student record routes. |

These routes preserve existing 401 authentication/session errors, 403
`PASSWORD_CHANGE_REQUIRED`, 403 missing-permission responses (without a machine
code), and 422 selector/pagination validation responses. Every response is
private/no-store. See [STUDENT-GRADES.md](STUDENT-GRADES.md).

## Enrollment eligibility (US-ENRL-001)

| HTTP | Code | Meaning |
|---|---|---|
| 409 | `ENROLL_UNIT_CEILING_EXCEEDED` | The selected sections exceed the curriculum-derived effective ceiling. `details` includes the prescribed load, approved overload, standing reduction, effective ceiling, attempted units, and units remaining. |
| 409 | `ENROLL_OVERLOAD_CAP_EXCEEDED` | The selected load is more than 9 units above the prescribed curriculum load. |
| 409 | `ENROLL_OVERLOAD_NOT_ELIGIBLE` | The student has neither completed 85% of the curriculum nor earned a previous regular-term GWA of 1.75 or better. `details` includes the graduating flag, GWA, and required GWA. |
| 409 | `ENROLL_SUMMER_SUBJECT_LIMIT` | A transferee, shiftee, returnee, or student taking a back subject selected more than two summer subjects. |
| 409 | `ENROLL_SCHEDULE_CONFLICT` | Two selected sections overlap. `details` identifies both course codes and section IDs plus the overlapping day and time. |
| 409 | `ENROLL_PERIOD_CLOSED` | Enrollment submission is outside the configured period. `details` includes its start and end. |
| 409 | `ENROLL_FINANCIAL_HOLD` | An unresolved financial hold blocks submission. `details` includes the office and outstanding amount. |
| 409 | `ENROLL_HOLD_ACTIVE` | An unresolved administrative or disciplinary hold blocks submission. `details` includes the office and hold type. |
| 409 | `ENROLL_STANDING_BLOCKED` | Stored College Dropping or University Dismissal standing blocks submission. |
| 409 | `ENROLL_TRANSFERRED_OUT` | Enrollment is blocked because a Certificate of Honorable Dismissal has already been issued for the student. |
| 409 | `ENROLL_SECTION_FULL` | A selected section had no seat at commit time. `details` includes the section id. |
| 422 | `DECISION_REMARKS_REQUIRED` | A Dean rejected an overload request without non-blank remarks. |
| 409 | `REQUEST_ALREADY_DECIDED` | An overload request already has an approved or rejected decision. |

`GET /api/v1/student/enrollment/eligibility` reports holds, a closed period, blocked
standing, and missing curriculum load as `isEligible: false` reasons in a 200
response. Those are state, not request errors. Missing `ReadEnrollment` remains
the standard 403 missing-permission response.

## Records requests (US-FORM-005)

| HTTP | Code | Meaning |
|---|---|---|
| 409 | `RECORDS_CLEARANCE_INCOMPLETE` | The Registrar attempted to issue a transcript or honorable dismissal while the student has open holds; `details.holds[]` lists each open hold. |
| 409 | `REQUEST_ALREADY_DECIDED` | The records request has already been issued or rejected. |
| 409 | `RECORDS_DOCUMENT_NOT_ISSUED` | A student attempted to download a document for a request that has not been issued. |
| 422 | `DECISION_REMARKS_REQUIRED` | The Registrar rejected a records request without non-blank remarks. |
| 404 | `RESOURCE_NOT_FOUND` | Unknown request, non-owner student reading/downloading another student's request or document, non-student session on student records routes, or unknown verification code. |
| 403 | `AUTH_INSUFFICIENT_ROLE` | Admin role lacks `ReadRecordsRequest` or `IssueRecords` (for example Finance on list/decide, or Dean/Chair on `PATCH`). |
| 503 | `RECORDS_DOCUMENT_UNAVAILABLE` | PDF rendering failed or timed out while issuing the official document. |
| 429 | `rate_limited` | More than ten `GET /api/v1/public/records/verify/{code}` checks per minute per IP. |

## Add and drop requests (US-ENRL-004)

| HTTP | Code | Meaning |
|---|---|---|
| 409 | `ENROLL_ADD_DROP_PERIOD_CLOSED` | The add and drop request was filed outside the academic term's add/drop deadline. `details` includes `periodStart` and `periodEnd`. |
| 409 | `ENROLL_BELOW_MINIMUM_LOAD` | Dropping course(s) takes total credit load below the minimum regular load of 12.0 units. `details` includes `minimumLoad` and `unitsAfter`. |
| 409 | `ENROLL_CURRICULUM_LOAD_UNAVAILABLE` | The student's curriculum has no prescribed load for this year level and semester. |
| 409 | `ENROLL_PREREQUISITE_NOT_MET` | A course requested to be added has unmet prerequisites. |
| 409 | `ENROLL_SECTION_FULL` | An added section had no available seat at commit time. |
| 409 | `ENROLL_SCHEDULE_CONFLICT` | An added section conflicts in schedule with another added or retained enrolled section. |
| 409 | `ENROLL_UNIT_CEILING_EXCEEDED` | The resulting schedule exceeds the student's curriculum-derived unit ceiling. |
| 409 | `REQUEST_ALREADY_DECIDED` | An add/drop request already has an approved or rejected decision. |
| 409 | `REQUEST_CONCURRENCY_CONFLICT` | A concurrent update changed the request version before decision commit. |
| 409 | `REQUEST_ALREADY_PENDING` | The student already has a pending add/drop request for this term. |
| 409 | `ENROLL_DUPLICATE_COURSE` | The resulting load holds two sections of the same course. |
| 409 | `COR_ENROLLMENT_NOT_FINAL` | Approving an add/drop request cannot update the assessment (`details.unmet` holds `NO_ASSESSMENT`) or the current certificate. Nothing changes. |
| 422 | `DECISION_REMARKS_REQUIRED` | A Chairperson or Dean rejected an add/drop request without non-blank remarks. |
| 404 | `RESOURCE_NOT_FOUND` | Student attempting to read another student's request, or admin reviewing a request outside their department/college scope (anti-probing). |
| 403 | — | Registrar attempting to mutate/decide an add/drop request lacks the required permission (`require_permission(APPROVE_ADD_DROP)`). |

## Faculty grade submission (US-FAC-001, US-FAC-003)

| HTTP | Code | Meaning |
|---|---|---|
| 409 | `GRADES_LOCKED` | The section's grades have already been finalized and locked. Any later draft save or finalize is refused. |
| 409 | `GRADE_MODE_LOCKED` | Changing a section's or course's grading mode while it has marks for the term is refused. |
| 409 | `VERSION_CONFLICT` | The supplied draft or finalize `version` does not match the current section version (`currentVersion` is returned). Nothing is saved. |
| 403 | `GRADE_DEADLINE_PASSED` | Final submission was attempted after the term's grade submission deadline (`deadline` is returned). Contact a Department Chair or the Registrar's Office for an administrative override. |
| 422 | `GRADE_MODE_MISMATCH` | A submitted mark does not fit the section's grading mode (for example, a number or `INC` on a `PASS_FAIL` section, or `PASS`/`FAIL` on a `NUMERIC` section). Returns `gradingMode` and `allowedMarks`. Nothing is saved. |
| 422 | `VALIDATION_ERROR` | One or more marks are outside the valid grading scale (1.00 to 5.00 in 0.25 steps excluding invalid increments, or `INC`), missing on finalize, or target a non-enrolled row; or on Incomplete completion filing when the proposed mark is outside 1.00 to 3.00 or the completion form file id is missing. |
| 409 | `INC_COMPLETION_WINDOW_CLOSED` | Filing or deciding a completion for an Incomplete grade that has already expired to `5.00` or passed its 365-day completion window. The mark remains `5.00`. |
| 409 | `INC_COMPLETION_PENDING` | A completion request for this Incomplete grade is already pending College Dean review. |
| 409 | `INC_ALREADY_COMPLETED` | This Incomplete grade has already been completed and endorsed. |
| 409 | `REQUEST_ALREADY_DECIDED` | An Incomplete completion request has already been endorsed or rejected. |
| 422 | `DECISION_REMARKS_REQUIRED` | A College Dean rejected an Incomplete completion without non-blank remarks. |
| 404 | `RESOURCE_NOT_FOUND` | The section or Incomplete record does not exist or is outside the signed-in faculty member's sections or the College Dean's own college (byte-identical apart from `request_id`). |

## Academic standing and appeals (US-ACAD-001)

| HTTP | Code | Meaning |
|---|---|---|
| 409 | `ACAD_APPEAL_NOT_ALLOWED` | Only a restricting standing (Warning Level 2, Probation, College Dropping, University Dismissal) can be appealed; Good Standing and Warning Level 1 cannot. |
| 409 | `ACAD_APPEAL_ALREADY_OPEN` | A student already has an open (`PENDING_REVIEW`) standing appeal for the same term. |
| 409 | `REQUEST_ALREADY_DECIDED` | The standing appeal has already been granted or denied. |
| 422 | `DECISION_REMARKS_REQUIRED` | Deciding a standing appeal requires non-blank remarks. |
| 404 | `RESOURCE_NOT_FOUND` | The standing record or appeal does not exist, belongs to another student, or is outside the Admin caller's department or college scope. |
| 403 | — | Session lacks the required permission (`ReadAcademicStanding`, `CreateStandingAppeal`, `ReadStandingAppeal`, or `DecideStandingAppeal`), or a Chairperson or Registrar attempted `PATCH /api/v1/admin/standing-appeals/{appealId}`. |

## Academic calendar (US-ACAD-003)

| HTTP | Code | Meaning |
|---|---|---|
| 422 | `CALENDAR_DATES_OUT_OF_ORDER` | Two calendar dates break the required order: term start, enrollment start, enrollment end, final exams, term end; enrollment periods EARLY, REGULAR, LATE overlap or run backwards; the add and drop deadline is before enrollment closes; the grade submission deadline is before the term ends; or an extension's `newEnd` is not after the current end. `details.fields` names the two dates, for example `["enrollmentPeriods.EARLY.end", "enrollmentPeriods.REGULAR.start"]`. Nothing is saved. |
| 409 | `CALENDAR_PERIOD_CLOSED` | A save or extension would change a period whose end (23:59:59 Asia/Manila) is already past. `details.period` names it (`EARLY`, `REGULAR`, `LATE`, `ADD_DROP`, `GRADE_SUBMISSION`, `FINAL_EXAMS`, `TERM`). |
| 409 | `CALENDAR_TERM_ALREADY_EXISTS` | Another term already has the same academic year and semester. |
| 422 | `VALIDATION_ERROR` | An extension with a blank `reason`, a calendar without a REGULAR enrollment period or with one period listed twice, or extending a period the term does not have. `details.fields` names the field. |
| 404 | `RESOURCE_NOT_FOUND` | Unknown `termId` on PUT or extension. |
| 403 | `AUTH_INSUFFICIENT_ROLE` | A write by any admin without `ManageAcademicCalendar` (only the Registrar holds it), or a non-admin session on `/admin/academic-calendar`. |

## Student account and payments (US-FIN-001)

| HTTP | Code | Meaning |
| :-- | :-- | :-- |
| 401 | `AUTH_SESSION_EXPIRED` | The student session expired. |
| 403 | - | Student lacks `ReadAssessment` or `ReadPayment`. |
| 404 | `RESOURCE_NOT_FOUND` | Non-student session or no accessible current-term account. |
| 503 | `SERVICE_UNAVAILABLE` | Financial data cannot be verified or the computed account exceeds supported storage precision. No partial financial mutation is committed. |

See [student account contracts and acceptance gates](STUDENT-ACCOUNT.md).

## Fee structure configuration (US-FIN-003)

| HTTP | Code | Meaning |
|---|---|---|
| 422 | `VALIDATION_ERROR` | A fee or rate value is negative. `field` names the violating field. |
| 422 | `INSTALLMENT_SUM_INVALID` | Installment percentage allocations do not sum to exactly 100. |
| 422 | `INSTALLMENT_DATE_ORDER` | An installment due date is earlier than the one before it. `dates` lists both out-of-order dates. |
| 409 | `FEE_STRUCTURE_IN_USE` | The fee structure cannot be modified because student assessments have already been generated for this term. |
| 404 | `RESOURCE_NOT_FOUND` | Unknown academic term ID. |
| 403 | — | Session lacks `ManageFeeStructure` permission (Registrar, Dean, or Chairperson). |

## Academic performance reports (US-RPT-002)

`GET /api/v1/admin/reports/grade-distribution`, `/standing`, `/retention`, and each `/export`.

| HTTP | Code | Meaning |
|---|---|---|
| 400 | `INVALID_INPUT` | A missing or malformed `termId`, `courseId`, or `entryYear`, or an export `format` other than `csv` or `pdf`. |
| 404 | `RESOURCE_NOT_FOUND` | Unknown `termId`, `courseId`, or `programCode`. |
| 403 | `AUTH_INSUFFICIENT_ROLE` | Session lacks `ReadAcademicReport`, or is a Finance account. |
| 200 | (none) | A group of 1 to 4 students has `count: null` and `suppressed: true` (AC-RPT-002.6). |

## Collection and revenue reports (US-RPT-003)

`GET /api/v1/admin/reports/collections`, `/revenue`, and each `/export`. Finance only.

| HTTP | Code | Meaning |
|---|---|---|
| 400 | `INVALID_INPUT` | A missing or malformed `termId`, `fromTermId`, or `toTermId`; `fromTermId` starts after `toTermId`; or an export `format` other than `csv` or `pdf`. |
| 404 | `RESOURCE_NOT_FOUND` | Unknown term id. |
| 403 | `AUTH_INSUFFICIENT_ROLE` | Any session but a Finance account holding `ReadFinancialReport` (Registrar, Dean, Chair, students). |

## The envelope

Every known application error has the same body:

```json
{
  "status": "error",
  "message": "Human-readable message, rendered to the user as-is.",
  "detail": "Human-readable message, rendered to the user as-is.",
  "request_id": "0188d021-c9c1-4fe6-bfa3-050b5fc268cf"
}
```

`message` is an alias of `detail`. `request_id` matches the `X-Request-ID`
response header and every log line for that request. **Include it in bug
reports**: it is what makes an opaque 500 traceable.

Rate-limit refusals use the same envelope plus a `code` and a `Retry-After`
header in seconds:

```json
{
  "status": "error",
  "message": "Too many requests. Please try again in 60 seconds.",
  "detail": "Too many requests. Please try again in 60 seconds.",
  "request_id": "0188d021-c9c1-4fe6-bfa3-050b5fc268cf",
  "code": "RATE_LIMIT_EXCEEDED"
}
```

Password-reset refusals use `RATE_LIMIT_EXCEEDED`; other endpoint limits use
`rate_limited`.

Validation errors (422) raised by FastAPI carry the field-level errors from
Pydantic in `detail` instead of a string.

### The optional `code` field

A few errors add a `code` key. `code` is a **stable machine-readable
identifier**, present only on errors the client must *act* on rather than
merely display. `detail` is prose for a human and may be reworded at any time;
`code` is contract and may not.

**Branch on `code`, never on `detail`.** The key is absent, not null, on errors
that do not define one.

Some errors add further fields, listed in the **Extra fields** column: the
lockout's `retry_after_seconds`, and the weak-password `unmet_rules`.

## Choosing a status

| Status | Class | Use when |
|---|---|---|
| 400 | `AppError` | the request is malformed in a way validation did not catch |
| 401 | `UnauthorizedError` | no credentials, or they are invalid or expired |
| 403 | `ForbiddenError` | authenticated, but not allowed to do this |
| 404 | `NotFoundError` | the resource does not exist **or the caller may not know it does** |
| 409 | `ConflictError` | the request conflicts with existing state (duplicate, already-consumed token) |
| 422 | `ValidationError` | a business rule rejected well-formed input (FastAPI's own 422 covers schema errors) |
| 423 | `AccountLockedError` | the sign-in subject is temporarily locked |
| 429 | | the caller exceeded a rate limit (raised by slowapi, rendered by our handler) |

**404 over 403 for someone else's resource.** Returning 403 confirms the id
exists, which is an enumeration oracle. Reserve 403 for a resource the caller can
see but may not act on.

## Writing the message

The frontend renders `detail` verbatim to a real person. So:

- **Plain language with a next step.** *"This link has expired. Request a new one
  to continue."*, not *"token_expired"*, not *"FK violation on user_id"*.
- **Never leak internals.** No table names, no SQL, no stack traces, no ids the
  user has no use for.
- **Identical messages where distinguishing them leaks.** Unknown account and
  wrong password must return the same 401, or the endpoint enumerates accounts.

## Registry

Every table has the same columns. A blank **Code** means the error carries no
`code` key.

### auth (every role's sign-in, sessions, MFA, recovery)

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 401 | | Invalid authentication token | JWT signature, expiry, or token-type check failed; a challenge token presented where a session is required; a token without a session id. Identical for all. | `auth/security.py`, `auth/service/sessions.py`, `auth/service/tokens.py`, `auth/service/role_sign_in.py` |
| 401 | | Not authenticated | No `Authorization` header (or Admin cookie). | `auth/dependencies.py` |
| 401 | | Incorrect email or password | Email sign-in failed. Identical for unknown account, wrong password, inactive or deleted user, and accounts that must use a role sign-in (student, faculty, Admin, Superadmin). | `auth/service/accounts.py`, `admin_auth/service.py` |
| 401 | `AUTH_INVALID_CREDENTIALS` | Invalid credentials. Please verify your Student ID, birthdate, and password. | Student sign-in failed. Byte-identical for unknown student number, wrong birthdate, wrong password, and inactive account. | `auth/exceptions.py` (raised by `student_auth/service.py`) |
| 401 | `AUTH_INVALID_CREDENTIALS` | Invalid employee ID or password. | Faculty sign-in failed. Byte-identical for unknown employee id, wrong password, and inactive account or faculty profile. | `auth/exceptions.py` (raised by `faculty_auth/service.py`) |
| 401 | `AUTH_SESSION_EXPIRED` | Your session has ended. Sign in again. | The server-side session is missing or idle past `SESSION_IDLE_TIMEOUT_MINUTES` (15), for every role; or an account-wide revocation changed the session generation. The session and its refresh tokens are deleted. | `auth/service/sessions.py`, `auth/security.py` |
| 401 | | User is no longer active | The account was deactivated after the token was issued. | `auth/dependencies.py`, `auth/service/sessions.py`, `auth/service/tokens.py` |
| 401 | | Refresh token already used | A rotated token was replayed. Revokes the user's whole token family. | `auth/service/tokens.py` |
| 401 | `AUTH_TEMPORARY_PASSWORD_EXPIRED` | Your temporary password has expired. Ask the system administrator to issue a new one. | A sign-in (student, faculty, Admin, Superadmin, `/auth/login`) with a correct temporary password past `TEMPORARY_PASSWORD_TTL_DAYS`, or a password change from one. **Only reachable after the credential step passes**, so a wrong password still gets that role's identical 401. Recorded on the sign-in ledger; does not count toward the lockout. A Superadmin must reissue (`POST /admin/users/{id}/reissue-temporary-password`). | `auth/service/role_sign_in.py`, `auth/service/passwords.py` |
| 401 | `AUTH_MFA_INVALID` | The security code or hardware-key response is invalid | A wrong TOTP code, an unknown or used recovery code, or an invalid hardware-key response. Counts toward the lockout. | `auth/service/mfa.py`, `admin_auth/service.py` |
| 401 | `AUTH_MFA_CODE_REUSED` | That security code has already been used; enter the current code | A TOTP time-step at or below the last accepted one. Counts toward the lockout. | `auth/service/mfa.py` |
| 401 | `AUTH_MFA_REQUIRED` | A second factor is required | An Admin or faculty challenge token presented where a completed session is required. | `admin_auth/dependencies.py`, `faculty_auth/dependencies.py` |
| 403 | `AUTH_MFA_ENROLLMENT_REQUIRED` | Set up multi-factor authentication to continue | Enrollment is not available or not finished: enrolling when TOTP is already enrolled, confirming without a pending seed, verifying before enrolling, or an Admin or faculty enrollment challenge presented as a session. | `auth/service/mfa.py`, `admin_auth/*`, `faculty_auth/*` |
| 403 | `AUTH_INSUFFICIENT_ROLE` | This action is not available to your role | The session is not a current MFA-completed session of the role the endpoint needs (student, faculty, Admin), or the faculty profile is inactive. | `auth/exceptions.py` (raised by each role's `dependencies.py`) |
| 403 | `SUPERADMIN_ROLE_REQUIRED` | A live MFA-completed Superadmin session is required | Live, verified, non-conflicting Superadmin MFA session required. Also every account-management route (`POST /admin/users`, `POST /admin/users/import`, `POST /admin/users/{id}/reissue-temporary-password`) called with another role's session. | `auth/service/sessions.py`, `iam/dependencies.py` |
| 403 | `PASSWORD_CHANGE_REQUIRED` | Change your temporary password to continue. | **Every authenticated route, for every role,** while the account holds a Superadmin-issued temporary password, except `POST /auth/change-password` (which clears it) and the logout routes. Refresh still rotates; the tokens it mints get this 403 too. | `auth/service/sessions.py` |
| 403 | `email_not_verified` | Verify your email address to continue. Check your inbox, or request a new verification link. | Email sign-in or refresh with a correct password, but the address is unverified. **Only reachable after the password check passes**; see below. | `auth/service/sessions.py` |
| 404 | `RESOURCE_NOT_FOUND` | Resource not found. | The record is absent or outside the caller's reach: an Admin position's scope, or a course section not assigned to the faculty member. Identical for both cases. | `auth/exceptions.py` |
| 503 | `SERVICE_UNAVAILABLE` | The schedule is temporarily unavailable. Please retry shortly. | Student schedule/export data is invalid or exceeds its generation bounds, or document generation/database access fails or exceeds the ten-second export deadline. No partial attachment; `Retry-After: 30` and private/no-store. | `schedule/exceptions.py` in `apps/api-student` |
| 400 | `INVALID_EMAIL_ADDRESS` | Enter a valid email address. | A reset request contains a malformed email. | `auth/service/passwords.py` |
| 400 | `AUTH_CURRENT_PASSWORD_INCORRECT` | Current password is incorrect | The current password supplied to `POST /auth/change-password` did not match. Uses 400 rather than 401 so clients do not mistake it for an expired session. | `auth/service/passwords.py` |
| 401 | `AUTH_RESET_TOKEN_INVALID` | Invalid or expired token | An unknown or inactive-user password reset token (or invalid email verification token) was submitted. | `auth/service/passwords.py`, `auth/service/verification.py` |
| 410 | `AUTH_RESET_TOKEN_EXPIRED` | The password reset link has expired; request a new one | A reset token older than its TTL was submitted. | `auth/service/passwords.py` |
| 410 | `AUTH_RESET_TOKEN_USED` | The password reset link has already been used; request a new one | An already-redeemed reset token was submitted. | `auth/service/passwords.py` |
| 422 | `AUTH_ID_FORMAT_INVALID` | Invalid Student ID format. | A student number fails `YYYY-NNNNN-XX-N`. Rejected before any lookup or password hash. | `auth/exceptions.py` (raised by `student_auth/service.py`) |
| 422 | `AUTH_ID_FORMAT_INVALID` | Invalid employee ID format. Expected format: YYYY-NNNNN-XX-N | An employee id fails the same format. Rejected before any lookup or password hash. | `auth/exceptions.py` (raised by `faculty_auth/service.py`) |
| 422 | `AUTH_PASSWORD_TOO_WEAK` | Password does not meet complexity requirements: ... | A new password on `POST /auth/reset-password` or `POST /auth/change-password` failed complexity requirements, or a password change tried to keep the temporary password (`unmet_rules: ["different from the temporary password"]`). Extra field `unmet_rules`. | `auth/service/passwords.py` |
| 423 | `AUTH_ACCOUNT_LOCKED` | Account temporarily locked after repeated sign-in failures | **The 5th failed password or MFA step in 15 minutes answers 423 itself, for every role**, and every further step answers 423 until the lock ends (15 minutes). Correct credentials are refused during the lock, and refused attempts do not extend it. An identifier that matches no account locks the same way. Extra field `retry_after_seconds`; `Retry-After` header. A security notice is sent to the account through the outbox. | `auth/service/lockout.py` |
| 429 | `rate_limited` | Too many requests. Please try again in N seconds. | A rate limit was exceeded on a sign-in or `/resend-verification`. `Retry-After` header. | `core/exceptions.py` |
| 429 | `RATE_LIMIT_EXCEEDED` | Too many requests. Try again later or use a link already sent to you. | A reset request exceeded the IP or shared address allowance. `Retry-After` header. | `auth/service/passwords.py`, `core/exceptions.py` |

**Why the `email_not_verified` 403 is safe.** It sits *after* the password check,
so it only ever tells a caller who already holds valid credentials that their own
address is unverified. Wrong password on an unverified account returns 401, never
403; `tests/domains/auth/test_email_flows.py` asserts it explicitly. Accounts with
a role sign-in get the 401 before this check, so it cannot reveal them either.

**Why the 423 is safe.** Unknown identifiers lock through a keyed pseudonym of the
identifier, so a lock is no evidence that an account exists.

### admin_auth

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 403 | `AUTH_ADMIN_PROFILE_REQUIRED` | An administrator position must be assigned before sign-in | The Admin has no active, complete position profile. | `admin_auth/exceptions.py` |

For `POST /auth/admin/mfa/webauthn/enroll` and `.../confirm`, an expired or
consumed challenge is an invalid auth token, an already-enrolled account receives
`AUTH_MFA_ENROLLMENT_REQUIRED`, and a locked account receives
`AUTH_ACCOUNT_LOCKED`. An invalid registration response returns `AUTH_MFA_INVALID`
and counts toward the lockout without issuing a session.

### superadmin_ops

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 404 | | Unknown override rule | The override rule id is not one the API defines. | `superadmin_ops/exceptions.py` |
| 404 | | Backup not found | No backup with that id. | `superadmin_ops/exceptions.py` |
| 409 | | A restore request already exists | A restore was requested for a backup that already has one. | `superadmin_ops/exceptions.py` |
| 409 | | Restore request is not pending | Approval of a restore that is not pending. | `superadmin_ops/exceptions.py` |
| 403 | `DUAL_AUTH_SAME_ACTOR` | A different Superadmin must approve the restore | A restore requester tried to approve their own request. | `superadmin_ops/exceptions.py` |
| 422 | `OVERRIDE_JUSTIFICATION_REQUIRED` | Override justification is required | Override reason missing, empty, or whitespace-only. | `superadmin_ops/exceptions.py` |
| 404 | | No restore was requested for this backup | `GET /superadmin/backups/{backup_id}/restore-requests` for a backup with no restore request. | `superadmin_ops/exceptions.py` |
| 409 | `BACKUP_CHECKSUM_MISMATCH` | The backup's SHA-256 does not match; the restore was stopped before anything was written | `POST .../restore-requests/approve`: the stored file's SHA-256 differs from the one recorded when it was taken. The request becomes `failed`, the audit trail gets the finished-restore row with `checksum_result: mismatch`, and nothing is written to the restore database (US-ADM-001, AC-ADM-001.4). | `superadmin_ops/exceptions.py` |
| 422 | `RESTORE_TARGET_FORBIDDEN` | RESTORE_DATABASE_URL must name an isolated database, never production | `POST .../restore-requests/approve` when `RESTORE_DATABASE_URL` is unset or names the same host and database as `DATABASE_URL` or `DIRECT_DATABASE_URL` (a Neon `-pooler` host counts as its direct host). Nothing runs and the request stays `pending` (US-ADM-001, AC-ADM-001.5). | `superadmin_ops/exceptions.py` |
| 503 | `BACKUP_STORAGE_NOT_CONFIGURED` | BACKUP_BUCKET is not set; there is no backup storage | `POST .../restore-requests/approve` on an environment without `BACKUP_BUCKET`, after the same-actor and target checks pass. | `superadmin_ops/exceptions.py` |

### monitoring (`/superadmin/monitoring`, admin app, US-ADM-003)

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 503 | `SERVICE_UNAVAILABLE` | System health data is temporarily unavailable. Please retry shortly. | Any monitoring endpoint when CloudWatch cannot be reached, a Logs Insights query fails or runs past `MONITORING_QUERY_TIMEOUT_SECONDS`, or `MONITORING_LOG_GROUPS` / `MONITORING_ALARM_PREFIX` is unset. Never answered with empty or zero numbers. `Retry-After: 30`. | `monitoring/exceptions.py` |
| 400 | `INVALID_INPUT` | 'from' must not be after 'to' | `GET /superadmin/monitoring/errors` with `from` later than `to`. Extra field `field: "from"`. | `monitoring/service.py` |
| 400 | `INVALID_INPUT` | The date range may span at most 30 days | The error log window is wider than 30 days. `field: "from"`. | `monitoring/service.py` |
| 400 | `INVALID_INPUT` | Unknown error code format | `code` is not letters, digits, and underscores (1 to 64). `field: "code"`. | `monitoring/service.py` |
| 400 | `INVALID_INPUT` | Status must be an error status from 400 to 599 | `status` outside 400 to 599. `field: "status"`. | `monitoring/service.py` |
| 400 | `INVALID_INPUT` | Only the newest 10000 errors can be paged | `offset + limit` above 10,000 (the Logs Insights row cap). `field: "offset"`. | `monitoring/service.py` |

### users

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 404 | | User {id} not found | No live user with that id, **or** someone else's profile on `GET /admin/users/{id}` without the Superadmin role and `ReadAllUser`. Identical for both cases, so the response never confirms the id. | `users/exceptions.py` |
| 422 | | Missing required profile fields: [...] | Onboarding completed with required fields unset. | `users/exceptions.py` |
| 401 | | Password is incorrect | Password confirmation failed on account deletion. | `users/exceptions.py` |
| 422 | | A deleted account cannot be reactivated | Deletion scrubs identity, so there is nothing to restore. | `users/exceptions.py` |
| 422 | | You cannot deactivate your own account through the admin endpoint... | An admin aimed `POST /admin/users/{id}/deactivate` at themselves. Refused because it has no undo through the API: reactivating needs `ManageUser`, which they would just have lost. Self-deactivation is `POST /users/me/deactivate`. | `users/exceptions.py` |
| 403 | | Missing required permission(s): ['ReadAllUser'] | `GET /admin/users` without `ReadAllUser`. A listing is inherently a cross-ownership read, so unlike `GET /admin/users/{id}` there is no self-service branch. | `users/exceptions.py` |
| 403 | | Missing required permission(s): ['ManageUser'] | Admin deactivate or reactivate without `ManageUser`. `ReadAllUser` alone does **not** confer it. | `users/exceptions.py` |
| 403 | `OVERRIDE_REQUIRED` | Admin suspension requires a justified override | `POST /admin/users/{id}/deactivate` aimed at an Admin; that needs the Superadmin override instead. | `users/service.py` |
| 403 | `OVERRIDE_TARGET_INVALID` | Override target must be an Admin | The Admin suspension override was aimed at a non-Admin. | `users/service.py` |
| 409 | `AUTH_ROLE_CONFLICT` | Admin and Superadmin memberships are mutually exclusive | A user was added to both groups. | `iam/service.py` |
| 409 | `USER_ALREADY_EXISTS` | Email already registered | `POST /admin/users` with an email some account already holds (case-insensitive, deleted accounts included). Extra field `field: "email"`. | `users/exceptions.py` |
| 409 | `USER_ALREADY_EXISTS` | Institutional ID already registered | `POST /admin/users` with a student number or employee id its profile table already holds. Extra field `field: "institutional_id"`. | `users/exceptions.py` |
| 409 | `USER_ALREADY_EXISTS` | An account with these details already exists | A concurrent create won the unique constraint after the checks passed (`POST /admin/users` or `POST /admin/users/import`). Extra field `field: null`. | `users/exceptions.py` |
| 422 | `ACCOUNT_PROGRAM_UNKNOWN` | Unknown or inactive program code | `POST /admin/users` for a student whose `program` names no active program. | `users/exceptions.py` |
| 422 | | (validation envelope) required for this role: ... | `POST /admin/users` without a field the role requires (student: `institutional_id`, `birthdate`, `program`, `year_level`; faculty: `institutional_id`, `department`; chairperson: `department`; dean: `college`), or with an invalid value (institutional id not `YYYY-NNNNN-XX-N`, birthdate not in the past, `year_level` outside 1 to 6, unknown `role`). The standard request-validation 422. | `users/schemas.py` |
| 404 | | User {id} not found | `POST /admin/users/{id}/reissue-temporary-password` for a missing, deleted, or deactivated account. | `users/service.py` |
| 422 | `VALIDATION_ERROR` | Unknown role filter | `GET /admin/users` or `GET /admin/users/export` with a `role` other than `STUDENT`, `FACULTY`, `ADMIN`, or `SUPERADMIN` (case-insensitive). Extra fields `field: "role"` and `allowed` (the four values). The submitted value is not echoed. | `users/exceptions.py` |

### user_import (`POST /admin/users/import`, admin app)

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 422 | `USER_IMPORT_INVALID` | The file was not imported; fix the listed rows and upload it again | **Nothing was created.** Extra field `errors`: every problem as `{"row", "column", "rule"}`, row numbers counting the header as row 1. Row problems: a missing or invalid field, a field the role requires, an unknown program, a wrong cell count, an email or institutional id duplicated in the file or already registered. File problems (`row` and `column` null, or row 1 for the header): not UTF-8, empty, no data rows, a missing, unknown, or repeated header column, more than `USER_IMPORT_MAX_ROWS` rows, broken CSV quoting. **No cell value is ever echoed.** | `user_import/exceptions.py` |
| 413 | `USER_IMPORT_TOO_LARGE` | The file is larger than N bytes | The upload exceeds `USER_IMPORT_MAX_BYTES`. Extra field `max_bytes`. | `user_import/exceptions.py` |

### iam

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 403 | | Missing required permission(s): [...] | The caller lacks a permission the endpoint requires. Also raised by `users` for `GET /admin/users` and admin deactivate or reactivate, through the same class so the two cannot diverge. Reading another profile by id answers 404 instead. | `iam/exceptions.py` |
| 403 | | Requires at least one of: [...] | The caller holds none of a set where any one would suffice. | `iam/exceptions.py` |
| 404 | | Unknown permissions: [...] | A policy referenced an action that does not exist. | `iam/exceptions.py` |
| 404 | | Permission {id} not found | `GET /iam/permissions/{id}` for an id that does not exist. | `iam/exceptions.py` |
| 404 | | Policy {id} not found | `GET /iam/policies/{id}` for an id that does not exist. | `iam/exceptions.py` |
| 404 | | Group {id} not found | `GET /iam/groups/{id}` for an id that does not exist. | `iam/exceptions.py` |

### items

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 404 | | Item {id} not found | No live item with that id, **or** someone else's item without `ReadAllItem`. 404 rather than 403 on purpose: a 403 would confirm the id exists. | `items/exceptions.py` |
| 403 | | You do not have access to this item | `PATCH` or `DELETE` on someone else's item by a caller who holds `ReadAllItem` (so may see it) but not `ModerateItem`. Without `ReadAllItem` the same request answers the 404 above. | `items/exceptions.py` |

### student_profile

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 403 | `PROFILE_FIELD_LOCKED` | One or more fields cannot be changed here. | `PATCH /student/profile` included one or more locked master fields (`firstName`, `lastName`, `middleName`, `birthdate`, `gender`, `civilStatus`, `studentId`, `program`, `programCode`, `catalogYear`, `yearLevel`, `enrollmentStatus`). Nothing is written. Extra field `details` (`lockedFields`, `petitionRoute`). | `student_profile/exceptions.py` |
| 422 | `VALIDATION_ERROR` | Validation failed for ... | `PATCH /student/profile` or an emergency-contact write sent a field that is not documented, left out a required one, or supplied an invalid email address or a phone number outside the Philippine mobile format (`+639XXXXXXXXX` or `09XXXXXXXXX`). Nothing is written. Extra fields `fields`, `errors`, `details`. | `student_profile/exceptions.py` |
| 413 | `FILE_TOO_LARGE` | File exceeds the 2 MB limit. Upload a JPEG or PNG image up to 2 MB. | `POST /student/profile/avatar` received a file larger than 2 MB (2,097,152 bytes). Nothing is saved. Extra fields `acceptedFormats`, `maxBytes`, and the same pair in `details`. | `student_profile/exceptions.py` |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Unsupported file format. Accepted formats are JPEG and PNG up to 2 MB. | `POST /student/profile/avatar` received content whose magic bytes are not JPEG or PNG (the file name and declared type are ignored), content with a JPEG or PNG signature that does not decode, a picture over 24 million pixels, or content that failed the upload security scan. Nothing is saved. Extra fields `acceptedFormats`, `maxBytes`, and the same pair in `details`. | `student_profile/exceptions.py` |
| 404 | `RESOURCE_NOT_FOUND` | Resource not found. | A profile or emergency contact requested by id does not exist or belongs to another student. | `auth/exceptions.py` (raised by `student_profile/service.py`) |

### audit

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 403 | | Missing required permission(s): ['ReadAllAuditEntry'] | `GET /audit` or `GET /audit/sign-in-attempts` without the permission. Deliberately **not** implied by `ManageIAM`: reading the trail and reshaping authorization are different powers. | `iam/exceptions.py` |

The audit trail and the sign-in ledger are append-only and have no write
endpoint at all. Entries arrive through the event bus, the outbox, and the
sign-in flows' own transactions; see `cbpupsis_shared/domains/audit/service.py`.

### notifications

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 404 | | Notification {id} not found | No notification with that id, **or** it belongs to somebody else. 404 rather than 403 for the same reason as items. | `notifications/exceptions.py` |
| 422 | | Unknown notification type: '...' | A preference named a type the application does not define. Refused rather than stored, because a preference that suppresses nothing would mislead the user. | `notifications/exceptions.py` |
| 422 | | '...' is a security notice and cannot be disabled | An attempt to switch off a non-optional type, such as a password change or an account lock. | `notifications/exceptions.py` |

Reading and clearing your **own** notifications carries no permission. The
service scopes every query to the caller, so there is no id a client could
supply to reach somebody else's. `ReadAllNotification` and
`ManageNotificationDelivery` exist only for crossing that boundary.

There is deliberately **no endpoint that creates a notification.** Notifications
arrive through the outbox.

### dashboard (student landing view)

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 400 | `INVALID_INPUT` | One or more query parameters contain invalid values. | A limit parameter is out of range (< 1 or > 50) or a year parameter is malformed. | `dashboard/exceptions.py` |
| 403 | | Missing required permission(s): ['ReadDashboard'] | A student session without `ReadDashboard`, which `seed_iam` grants to the student group. | `iam/exceptions.py` |

A panel that cannot be read is not an HTTP error: the answer is 200 with the panel's
value null (or an empty list) and a message for it in `panel_errors`. Only expected
failures (`AppError`) are reported that way; anything else is a 500.

### curriculum and sections (admin catalog management)

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 422 | `CATALOG_PREREQUISITE_CYCLE` | Prerequisite or co-requisite creates a cycle. | Creating or editing a course or publishing a curriculum version where prerequisite or co-requisite relationships form a direct self-reference or multi-course cycle. Extra field `details.cycle` listing the course codes in the cycle. | `curriculum/exceptions.py` |
| 409 | `CATALOG_VERSION_IN_USE` | Cannot delete a curriculum version with bound students. | Deleting a curriculum version while one or more student profiles remain bound to it. | `curriculum/exceptions.py` |
| 409 | `SECTION_CAPACITY_BELOW_ENROLLED` | Section capacity cannot be lower than the enrolled count. | Updating a section's capacity to a value lower than the number of active enrollments in that section. Extra field `details.enrolled` containing the current enrolled count. | `sections/exceptions.py` |
| 409 | `COURSE_ALREADY_EXISTS` | The course code is already in the catalog. | Creating or renaming a course to a code that exists. |
| 409 | `CURRICULUM_VERSION_ALREADY_EXISTS` | The program already has this curriculum version. | Publishing a version with an existing year. |
| 409 | `SECTION_ALREADY_EXISTS` | The section already exists for this course and term. | Creating a duplicate section. |
| 404 | `RESOURCE_NOT_FOUND` | Resource not found. | The course, program, curriculum version, section, faculty member, or student does not exist or is outside the caller's department or college scope. | `auth/exceptions.py` (raised by `curriculum/service.py`, `sections/service.py`, `admin_catalog/service.py`) |
| 403 | `AUTH_INSUFFICIENT_ROLE` | This action is not available to your role | A College Dean, Registrar, or non-Admin attempts an admin catalog write (`ManageCatalog` or `ApproveSubstitution`), or a non-Admin attempts to read the admin catalog (`ReadCatalog`). | `auth/exceptions.py` (raised by `admin_auth/dependencies.py`) |

### student payments and Xendit

| Status | Code | Message | When | Raised in |
|---|---|---|---|---|
| 400 | `IDEMPOTENCY_KEY_REQUIRED` | A non-empty Idempotency-Key header is required. | `POST /student/payments` omits the header or sends only whitespace. | `billing/exceptions.py` |
| 409 | `PAYMENT_IN_PROGRESS` | A payment with this idempotency key is still being created. | The same student retries a key while its original attempt is still processing. The response includes `Retry-After`. | `billing/exceptions.py` |
| 422 | `AMOUNT_EXCEEDS_BALANCE` | The payment amount exceeds the available balance. | The requested amount exceeds the account balance after pending payment reservations. | `billing/exceptions.py` |
| 502 | `PAYMENT_GATEWAY_ERROR` | The payment gateway rejected the request. | Xendit rejects session creation; the sanitized gateway reason is returned separately. | `billing/exceptions.py` |
| 504 | `PAYMENT_GATEWAY_TIMEOUT` | The payment gateway did not respond in time. The attempt remains pending. | Xendit session creation times out. Reconciliation owns the uncertain attempt. | `billing/exceptions.py` |
| 401 | `WEBHOOK_SIGNATURE_INVALID` | The webhook signature or timestamp is invalid. | Xendit's `x-callback-token` does not match, is absent, or the event timestamp falls outside the allowed window. No payment state is read or changed. | `billing/exceptions.py`, `payments/router.py` |

There is deliberately no `DUPLICATE_PAYMENT` code. Completed idempotency-key
replays return their original response; duplicate valid webhooks return 200 and
do not settle the balance again.

### Removed in this revision

These were returned by earlier builds and no longer are. Clients branching on
them must move to the rows above.

| Was | Now |
|---|---|
| Student 423 `ACCOUNT_LOCKED` with `data.retry_after_seconds` | 423 `AUTH_ACCOUNT_LOCKED` with top-level `retry_after_seconds` |
| Faculty 400 `INVALID_INPUT` | 422 `AUTH_ID_FORMAT_INVALID` |
| Faculty 401 `AUTH_FAILED` "... {n} attempts remaining before lockout." | 401 `AUTH_FAILED` "Invalid employee ID or password." |
| Faculty 401 `AUTH_MFA_INVALID` "The code has expired..." and other faculty-only MFA wordings | 401 `AUTH_MFA_INVALID` with the shared message |
| Faculty 403 `PERMISSION_DENIED` (audit deletion refused) | 405: the ledger has no write endpoint |
| Faculty 503 `SERVICE_UNAVAILABLE` | The generic 500 with a `request_id` |
| Student 401 "Your session has expired due to inactivity." | 401 `AUTH_SESSION_EXPIRED` "Your session has ended. Sign in again." |
| Admin 404 "Resource not found" (no period) | 404 `RESOURCE_NOT_FOUND` "Resource not found." |
| 403 `Missing required permission(s): ['ReadAllUser']` (or 403 `SUPERADMIN_ROLE_REQUIRED`) on `GET /admin/users/{id}` for another user's profile | 404 `User {id} not found` |
| 403 `You do not have access to this item` on `PATCH` or `DELETE /items/{id}` for someone else's item, without `ReadAllItem` | 404 `Item {id} not found` |
| 422 `INVALID_CLIENT_ADDRESS` on every sign-in route (student, faculty, admin, superadmin, `/auth/login`) | No error: the sign-in proceeds and the session and sign-in ledger record a NULL address |
| `POST /auth/register` (201, 409 "Email already registered", 429 `rate_limited`) | 404: there is no public registration. A Superadmin creates accounts with `POST /admin/users` or `POST /admin/users/import` |
| 409 "Email already registered" (no code) on `POST /admin/users` | 409 `USER_ALREADY_EXISTS` with `field` |
| `POST /admin/users` body `{email, password, full_name}` | The account fields (`first_name`, `surname`, `email`, `role`, and the role's fields); the system generates the password |

## Optional Google Calendar integration

| Status | Code | Client action |
| --- | --- | --- |
| 400 | `GOOGLE_CALENDAR_INVALID_STATE` | Start authorization again; state expired, was replayed, or belongs to another student/session. |
| 409 | `GOOGLE_CALENDAR_CONFLICT` | Inspect connection status; connect first, wait for active sync/revocation, or respect the ten-term limit. |
| 503 | `GOOGLE_CALENDAR_UNAVAILABLE` | Integration is disabled/misconfigured, Google authorization/identity verification failed, or callback exceeded 25 seconds. Retry-After: 30; a failed callback requires fresh authorization, not replay of the consumed state/code. No provider payload or credential is returned. |

Google endpoints redact validation inputs. Background `last_error` is a sanitized
status, not a new HTTP error envelope: see [the integration guide](GOOGLE-CALENDAR.md).
`reconnectRequired`, `permissionDenied`, `calendarMissing`, and
`calendarCreationUncertain` need connection/operator attention. Transient quota,
provider, source or deadline failures have a backed-off `next_sync_at`.

## Academic enrollment and waivers (#99)

| Status | Code | When / client action |
| --- | --- | --- |
| 409 | `ENROLL_PREREQUISITE_NOT_MET` | Final prerequisite pass absent or filing condition unsupported. Inspect `details.unmet` course, mark, requiredRange (1.00-3.00). |
| 409 | `ENROLL_THIRD_YEAR_GATE` | PE 1-4 or six earned NSTP units incomplete; inspect peCompleted/peRequired/nstpCompleted/nstpRequired. |
| 409 | `ENROLL_PE_SEQUENCE` | Multiple PE courses this regular term without server-confirmed graduating final-term exception. |
| 409 | `ENROLL_WAIVER_PENDING` | Matching waiver is not fully approved, or a duplicate live filing exists. |
| 409 | `ENROLL_WAIVER_STEP_MISMATCH` | Reviewer is not assigned to the current pending step. |
| 409 | `REQUEST_ALREADY_DECIDED` | Terminal waiver cannot be acted on again. |
| 422 | `DECISION_REMARKS_REQUIRED` | Supply nonblank remarks when rejecting. |
| 422 | `VALIDATION_ERROR` | Registrar final approval requires a nonblank external vpaaReference. |
| 409 | `ENROLL_ASSESSMENT_UNAVAILABLE` | Submit could not compute an assessment (no fee structure for the program and term, or no student profile). Nothing is saved; contact the Registrar. |
| 409 | `ENROLL_ACADEMIC_DATA_UNAVAILABLE` | Authoritative curriculum/classification/term metadata is unavailable; contact the owning academic data team. Do not bypass checks. |
| 422 | `CURRICULUM_PREREQUISITE_CYCLE` | Internal guarded catalogue writer would introduce a self/multicourse cycle; no edges are persisted. |

Waiver admin scope violations use existing 404 `RESOURCE_NOT_FOUND`, not 403;
non-reviewer positions use 403 `PERMISSION_DENIED`. See
[the academic enrollment contract](ENROLLMENT-ACADEMIC-CHECKS.md) for dependencies,
authorization, provisional policy and production-data readiness gates.

## Adding a code

1. Raise the semantic error **from the service layer**, never from a router and
   never as a bare `HTTPException`. Raise a **named error from the domain's own
   `exceptions.py`** (or a shared `auth` class when every role means the same
   thing), not `NotFoundError(f"...")` at the call site. A `get_X` that finds
   nothing returns `None`; the service decides what that absence means.
2. Add the row above in the same commit.
3. Add or extend the test asserting the status *and* the message.
4. If the frontend must branch on it, say so in the PR: a new error is a
   contract change.
