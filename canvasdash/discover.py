"""Discovery + lookups against the Canvas LMS REST API.

All endpoints and field names here were verified against Instructure's official API docs
(see docs/DESIGN_NOTES.md, "Verified against official docs").

Canvas hands back several things Blackboard made us derive: ``late`` and ``missing`` are
booleans on the submission, the roster call already carries names/emails/avatars, and every
attempt of every student in a course arrives from a single paginated endpoint.
"""
from __future__ import annotations

from dataclasses import dataclass

from .api import CanvasClient
from .config import Config
from .util import sanitize

# Submission types that never produce anything to collect, so their assignments are skipped.
UNSUBMITTABLE_TYPES = {"none", "not_graded", "on_paper", "wiki_page", "external_tool"}
# Canvas seeds every course with a "Test Student" for Student View. It is not a real
# enrollment and would otherwise show as permanently missing in every course.
TEST_STUDENT_NAME = "test student"


@dataclass
class Course:
    id: str            # Canvas course id, e.g. "12345"
    name: str
    code: str          # human course code, e.g. "PHYS-301-001"
    term_id: str = ""    # the course's enrollment-term id; "" if none
    term_name: str = ""  # the term's display name, e.g. "Fall 2026"

    @property
    def label(self) -> str:
        return sanitize(self.name or self.code or self.id)


@dataclass
class NameInfo:
    family: str
    given: str
    username: str
    email: str = ""
    avatar_url: str = ""

    @property
    def label(self) -> str:
        """Filename prefix: LastName_FirstName_login (sanitized). Filenames keep the login
        id, not the email (emails contain '@' and are noisier in a filename)."""
        parts = [p for p in (self.family, self.given, self.username) if p]
        return sanitize("_".join(parts)) if parts else "unknown"

    @property
    def display(self) -> str:
        """Human-readable: 'Family, Given (email)'. Falls back to the login id if no email."""
        ident = self.email or self.username
        name = ", ".join(p for p in (self.family, self.given) if p) or ident or "Unknown"
        if ident and (self.family or self.given):
            return f"{name} ({ident})"
        return name


def get_self(client: CanvasClient) -> dict:
    """The profile of whoever owns the access token. Used by ``--check`` to show *whose*
    token is configured — the fastest way to catch a token pasted from the wrong account."""
    return client.get("/api/v1/users/self") or {}


def list_instructor_courses(client: CanvasClient, config: Config) -> list[Course]:
    """Return the courses the token's owner teaches.

    Canvas scopes this to the caller automatically — ``enrollment_type=teacher`` asks for the
    courses where *this* user is a teacher, so there is no username to configure and no way
    to reach someone else's courses. The result is then narrowed by ``term_filter`` (semester
    names, the recommended default) and/or ``course_filter`` (specific ids or codes).
    """
    raw = client.get_all("/api/v1/courses", params={
        "enrollment_type": "teacher",
        "enrollment_state": "active",
        "state[]": "available",
        "include[]": "term",
    })

    courses: list[Course] = []
    for c in raw:
        cid = c.get("id")
        if cid is None:
            continue
        term = c.get("term") or {}
        courses.append(Course(
            id=str(cid),
            name=c.get("name") or "",
            code=c.get("course_code") or "",
            term_id=str(term.get("id") or ""),
            term_name=term.get("name") or "",
        ))

    # Semester/term filter (recommended default): match user-supplied names against each
    # course's term name (case-insensitive substring), or its term id exactly.
    if config.term_filter:
        wanted_terms = [w.strip().lower() for w in config.term_filter if w.strip()]
        courses = [c for c in courses if _matches_term(c, wanted_terms)]

    if config.course_filter:
        wanted = {str(w) for w in config.course_filter}
        courses = [c for c in courses if c.id in wanted or c.code in wanted]

    return courses


def _matches_term(course: Course, wanted_terms: list[str]) -> bool:
    """True if the course's term matches any wanted term. A wanted string matches when it
    equals the term id, or is a substring of the term's name (so 'Fall 2026' matches a term
    named 'Fall 2026 Undergraduate'). Both compared case-insensitively."""
    tid = (course.term_id or "").lower()
    tname = (course.term_name or "").lower()
    for w in wanted_terms:
        if w and (w == tid or (tname and w in tname)):
            return True
    return False


def list_assignments(client: CanvasClient, course_id: str) -> list[dict]:
    """Published assignments students can actually submit something to."""
    assignments = client.get_all(
        f"/api/v1/courses/{course_id}/assignments", params={"include[]": "all_dates"}
    )
    out = []
    for a in assignments:
        if not a.get("published"):
            continue
        types = {str(t) for t in (a.get("submission_types") or [])}
        if not types or types <= UNSUBMITTABLE_TYPES:
            continue
        out.append(a)
    return out


def column_due(assignment: dict) -> str | None:
    """The assignment's base due date.

    Canvas also supports per-section/per-student overrides (``all_dates``); those are
    already requested above and are reflected in each submission's own ``late``/``missing``
    flags, which is what the dashboard actually keys off."""
    return assignment.get("due_at")


def column_name(assignment: dict) -> str:
    return assignment.get("name") or str(assignment.get("id") or "") or "Unnamed assignment"


def get_student_roster(client: CanvasClient, course_id: str) -> dict[str, NameInfo]:
    """Enrolled students as ``user_id -> NameInfo``.

    Canvas returns name, email, and avatar on the roster record itself, so unlike the
    Blackboard version this is the *only* identity call the tool makes — no per-student
    lookup, no N+1 across the roster."""
    members = client.get_all(f"/api/v1/courses/{course_id}/users", params={
        "enrollment_type[]": "student",
        "enrollment_state[]": "active",
        "include[]": ["email", "avatar_url"],
    })
    roster: dict[str, NameInfo] = {}
    for m in members:
        uid = m.get("id")
        if uid is None:
            continue
        if (m.get("name") or "").strip().lower() == TEST_STUDENT_NAME:
            continue
        roster[str(uid)] = name_info(m)
    return roster


def _split_sortable_name(user: dict) -> tuple[str, str]:
    """(family, given) for a Canvas user.

    ``sortable_name`` ("Cooper, Sheldon") is the only field that reliably separates the two
    halves — ``name`` is a free-form display string that may be a nickname, a mononym, or
    carry a suffix."""
    sortable = (user.get("sortable_name") or "").strip()
    if "," in sortable:
        family, _, given = sortable.partition(",")
        return family.strip(), given.strip()
    display = (user.get("name") or sortable or "").strip()
    if " " in display:
        given, _, family = display.rpartition(" ")
        return family.strip(), given.strip()
    return display, ""


def name_info(user: dict) -> NameInfo:
    family, given = _split_sortable_name(user)
    # login_id is what the instructor recognizes, but Canvas withholds it without the right
    # permission — fall back to the SIS id, then the opaque numeric id, so a filename prefix
    # always carries *something* identifying.
    username = str(user.get("login_id") or user.get("sis_user_id") or user.get("id") or "")
    return NameInfo(family=family, given=given, username=username,
                    email=(user.get("email") or "").strip(),
                    avatar_url=user.get("avatar_url") or "")


def get_submissions(client: CanvasClient, course_id: str) -> dict[tuple[str, str], dict]:
    """Every student's submission for every assignment in one course, keyed by
    ``(assignment_id, user_id)``.

    This single bulk endpoint replaces Blackboard's per-column attempts call — one paginated
    request covers the whole course instead of one request per assignment.
    ``submission_history`` carries the individual attempts, because Canvas increments
    ``attempt`` on the same submission object rather than creating a new one per
    resubmission."""
    rows = client.get_all(f"/api/v1/courses/{course_id}/students/submissions", params={
        "student_ids[]": "all",
        "include[]": "submission_history",
        "grouped": "false",
    })
    out: dict[tuple[str, str], dict] = {}
    for s in rows:
        aid, uid = s.get("assignment_id"), s.get("user_id")
        if aid is None or uid is None:
            continue
        out[(str(aid), str(uid))] = s
    return out


def get_attempts(submission: dict | None) -> list[dict]:
    """The individual submitted attempts inside one Canvas submission, oldest first.

    Each ``submission_history`` entry has its own ``attempt`` number, ``submitted_at``,
    ``attachments``, and ``body`` — exactly the shape the downloader and the "union files
    across attempts" merge in ``main`` already expect."""
    if not submission:
        return []
    history = submission.get("submission_history")
    attempts = history if isinstance(history, list) and history else [submission]
    return [a for a in attempts if is_submitted(a)]


def attempt_key(course_id: str, assignment_id: str, user_id: str, attempt: dict) -> str:
    """A stable per-attempt key for ``state.json``.

    Canvas has no attempt id, so identity is the tuple. The **attempt number matters**:
    without it a resubmission would reuse the previous attempt's state entry and would never
    be reported as new."""
    return f"{course_id}:{assignment_id}:{user_id}:{attempt.get('attempt') or 1}"


def is_submitted(attempt: dict) -> bool:
    """True for an attempt the student actually turned in.

    Canvas returns a placeholder submission for every enrolled student, submitted or not, so
    the presence of a timestamp — not the existence of the record — is the test."""
    if not attempt or not attempt.get("submitted_at"):
        return False
    return attempt.get("workflow_state") != "unsubmitted"


def submission_timestamp(attempt: dict) -> str | None:
    return attempt.get("submitted_at")


def is_late(attempt: dict, due_dt, submitted_dt) -> bool:
    """Whether this attempt counts as late.

    Canvas computes this itself and accounts for per-student due-date overrides and late
    policies, so its flag wins. The date comparison is the fallback for an attempt that
    doesn't carry one, and matches what the Blackboard version did."""
    flag = attempt.get("late")
    if isinstance(flag, bool):
        return flag
    return bool(due_dt and submitted_dt and submitted_dt > due_dt)


class NameResolver:
    """Resolves ``user_id -> NameInfo`` from the rosters already fetched this run.

    Canvas's roster call returns full identity, so this makes no API calls of its own; it
    accumulates each course's roster and answers lookups. The email fallback
    (``<login_id>@<student_email_domain>``) is applied here so the domain stays a single
    config concern.
    """

    def __init__(self, client: CanvasClient | None = None, email_domain: str = ""):
        self.client = client
        self.email_domain = email_domain
        self._cache: dict[str, NameInfo] = {}

    def add_roster(self, roster: dict[str, NameInfo]) -> dict[str, NameInfo]:
        """Register a course roster, filling in the configured email fallback. Returns the
        roster holding the same NameInfo objects the resolver will hand out."""
        resolved: dict[str, NameInfo] = {}
        for uid, info in roster.items():
            if not info.email and info.username and self.email_domain and "@" not in info.username:
                info = NameInfo(family=info.family, given=info.given, username=info.username,
                                email=f"{info.username}@{self.email_domain}",
                                avatar_url=info.avatar_url)
            self._cache[uid] = info
            resolved[uid] = info
        return resolved

    def resolve(self, user_id: str) -> NameInfo:
        info = self._cache.get(user_id)
        if info is not None:
            return info
        # Work from someone no longer on the active roster (dropped or concluded). Show the
        # id rather than dropping their submission out of the dashboard entirely.
        return NameInfo(family="", given="", username=str(user_id or ""), email="")
