"""Fixed values for the faculty evaluation domain (US-FORM-001)."""

from __future__ import annotations

#: Student permission: list own sections and submit one evaluation per section.
CREATE_FACULTY_EVALUATION = "CreateFacultyEvaluation"
#: Admin permission (Chair and Dean): read results for sections in scope.
READ_ALL_FACULTY_EVALUATION = "ReadAllFacultyEvaluation"

#: Admin positions whose scope can read results: Chair by department, Dean by
#: college. Registrar and Finance hold no ``ReadAllFacultyEvaluation``.
RESULT_READER_POSITIONS = frozenset({"chairperson", "dean"})

#: Published once per student per period by the daily evaluation job while a
#: period is open (email template 11, "Faculty Evaluation Period is Now Open").
EVALUATION_PERIOD_OPEN_EVENT = "evaluations.period_open"

RATING_MIN = 1
RATING_MAX = 5
COMMENT_MAX_LENGTH = 2000

#: The questions every evaluation answers, as ``(id, text)``. Ratings are keyed
#: by these ids. They follow the four areas of the NBC 461 faculty evaluation
#: instrument; the id is the contract, the text may be reworded.
QUESTIONS: tuple[tuple[str, str], ...] = (
    (
        "commitment",
        "Commitment: comes to class prepared and on time, and treats students "
        "with respect.",
    ),
    (
        "knowledge_of_subject",
        "Knowledge of subject: explains the lessons clearly and relates them to "
        "practice.",
    ),
    (
        "independent_learning",
        "Teaching for independent learning: encourages students to think, ask, "
        "and learn on their own.",
    ),
    (
        "management_of_learning",
        "Management of learning: uses class time well and gives clear tasks, "
        "feedback, and grading.",
    ),
)
QUESTION_IDS: tuple[str, ...] = tuple(question_id for question_id, _ in QUESTIONS)
