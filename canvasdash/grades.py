"""The local gradebook: scores you type in the dashboard, plus their export and posting.

Scores live in ``~/.canvasdash/grades.json``, keyed by identity — ``(course_id, assignment_id,
user_id)`` — not by dashboard run, so every regenerated snapshot shows the same scores.

Two processes touch the file: the opener companion writes a cell on each ``POST /grade``, and
the morning run reads it while rendering. Writes are therefore read-modify-write under a
re-read, then atomic (temp file + ``os.replace``), the same pattern ``state.py`` uses.

**Nothing here is called by the dashboard's JavaScript.** The browser only ever reaches
``set_score`` through the local companion; ``post_to_canvas`` is reachable solely from the
``--post-grades`` command. See docs/GRADEBOOK.md §0.
"""
from __future__ import annotations

import csv
import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .util import fs_path, sanitize

GRADES_VERSION = 1


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _key(course_id, assignment_id, user_id) -> str:
    return f"{course_id}:{assignment_id}:{user_id}"


class GradeStore:
    """Load/modify/save the local scores file."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: dict = {"version": GRADES_VERSION, "scores": {}}
        self.reload()

    def reload(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return  # keep whatever we have rather than crash on a corrupt file
        if isinstance(loaded, dict) and isinstance(loaded.get("scores"), dict):
            self.data = loaded

    def get(self, course_id, assignment_id, user_id) -> dict:
        return self.data["scores"].get(_key(course_id, assignment_id, user_id), {})

    def scores_for(self, course_id, assignment_id) -> dict[str, dict]:
        """Every recorded cell for one assignment, as ``user_id -> record``."""
        prefix = f"{course_id}:{assignment_id}:"
        return {k[len(prefix):]: v for k, v in self.data["scores"].items()
                if k.startswith(prefix)}

    def set_score(self, course_id, assignment_id, user_id, score, comment: str = "") -> dict:
        """Record one cell. ``score`` of None or "" clears it.

        Re-reads the file first so a concurrent write from the other process isn't lost."""
        self.reload()
        k = _key(course_id, assignment_id, user_id)
        if score is None or score == "":
            record = self.data["scores"].get(k)
            if record is None and not comment:
                return {}
            record = dict(record or {})
            record["score"] = None
        else:
            record = dict(self.data["scores"].get(k) or {})
            record["score"] = float(score)
        if comment or "comment" in record:
            record["comment"] = comment
        record["updated_at"] = _now_iso()
        self.data["scores"][k] = record
        self.save()
        return record

    def mark_posted(self, course_id, assignment_id, user_id, posted_score) -> None:
        """Remember what we last pushed to Canvas, so a re-post is a no-op and an edit made
        in Canvas afterwards is detectable as drift.

        Saves immediately. It has to: ``set_score`` re-reads the file before writing (to avoid
        losing the companion's concurrent writes), so an unsaved ``posted_score`` held only in
        memory would be silently discarded by the next edit — and the drift guard would then
        have nothing to compare against."""
        k = _key(course_id, assignment_id, user_id)
        record = dict(self.data["scores"].get(k) or {})
        record["posted_score"] = posted_score
        record["posted_at"] = _now_iso()
        self.data["scores"][k] = record
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True))
        tmp.replace(self.path)  # atomic on POSIX
        try:
            os.chmod(self.path, stat.S_IRUSR | stat.S_IWUSR)  # 0600 — FERPA data
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# CSV export, in the shape Canvas's Grades > Import accepts
# --------------------------------------------------------------------------- #

CSV_HEADER = ["Student", "ID", "SIS User ID", "SIS Login ID", "Section"]
POINTS_POSSIBLE_LABEL = "    Points Possible"


def assignment_column(name: str, assignment_id) -> str:
    """Canvas matches an import column to an existing assignment by the id in parentheses.
    Without it, importing would silently create a duplicate assignment."""
    return f"{name} ({assignment_id})"


def write_course_csv(path: Path, course, assignments, students, store: GradeStore,
                     section: str = "") -> Path:
    """Write one course's scores as a Canvas-importable CSV.

    assignments: list of ``(assignment_id, name, points_possible)`` in column order
    students:    list of ``(user_id, NameInfo)`` in row order
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    header = CSV_HEADER + [assignment_column(n, a) for a, n, _ in assignments]
    points_row = [POINTS_POSSIBLE_LABEL, "", "", "", ""] + [
        ("" if p is None else p) for _, _, p in assignments]

    tmp = path.with_suffix(".csv.tmp")
    with open(fs_path(tmp), "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(header)
        writer.writerow(points_row)
        for uid, info in students:
            name = ", ".join(p for p in (info.family, info.given) if p) or info.username
            row = [name, uid, "", info.username, section or (course.code or "")]
            for aid, _, _ in assignments:
                record = store.get(course.id, aid, uid)
                score = record.get("score")
                row.append("" if score is None else score)
            writer.writerow(row)
    tmp.replace(path)  # atomic
    return path


def course_csv_path(config, course) -> Path:
    return config.gradebook_dir / f"{sanitize(course.label)}.csv"


# --------------------------------------------------------------------------- #
# Optional: push the local scores into Canvas
# --------------------------------------------------------------------------- #

@dataclass
class GradeChange:
    course_id: str
    assignment_id: str
    assignment_name: str
    user_id: str
    student: str
    local_score: float | None
    canvas_score: float | None
    posted_score: float | None = None

    @property
    def drifted(self) -> bool:
        """True when Canvas's score is no longer what we last posted — i.e. somebody edited it
        there. Overwriting that would silently discard their change."""
        if self.posted_score is None:
            return False
        return not _same_score(self.canvas_score, self.posted_score)

    def describe(self) -> str:
        canvas = "—" if self.canvas_score is None else _fmt(self.canvas_score)
        local = "—" if self.local_score is None else _fmt(self.local_score)
        return f"{self.student:<34} {self.assignment_name:<24} {canvas:>7} -> {local:>7}"


def _fmt(value) -> str:
    return f"{value:g}" if isinstance(value, (int, float)) else str(value)


def _same_score(a, b) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return str(a) == str(b)


def plan_changes(store: GradeStore, course, assignments, submissions, names) -> list[GradeChange]:
    """Diff the local store against Canvas's current scores.

    ``submissions`` is the ``(assignment_id, user_id) -> submission`` map from
    ``discover.get_submissions``. Cells whose local score already matches Canvas are omitted, so
    a re-run after a successful post reports nothing to do.
    """
    changes: list[GradeChange] = []
    for aid, name, _points in assignments:
        for uid, record in store.scores_for(course.id, aid).items():
            local = record.get("score")
            if local is None:
                continue  # clearing a grade in Canvas is not something we do implicitly
            submission = submissions.get((str(aid), str(uid))) or {}
            canvas = submission.get("score")
            if _same_score(canvas, local):
                continue
            changes.append(GradeChange(
                course_id=course.id, assignment_id=str(aid), assignment_name=name,
                user_id=str(uid), student=names.resolve(str(uid)).display,
                local_score=local, canvas_score=canvas,
                posted_score=record.get("posted_score"),
            ))
    return changes


UNPOSTABLE_REASONS = {
    "anonymous_grading": "uses anonymous grading",
    "moderated_grading": "uses moderated grading",
}


def unpostable_reason(assignment: dict) -> str:
    """Why this assignment can't be graded through the API, or '' if it can.

    Anonymous and moderated grading both mean Canvas deliberately controls who may set a score
    and when; pushing through them would either fail or produce a result the instructor didn't
    intend, so refuse with an explanation instead."""
    for flag, reason in UNPOSTABLE_REASONS.items():
        if assignment.get(flag):
            return reason
    return ""


def post_changes(client, course, changes: list[GradeChange], store: GradeStore,
                 comments: bool = True) -> list[str]:
    """Push ``changes`` to Canvas, one bulk request per assignment.

    Canvas's ``update_grades`` endpoint takes a whole assignment's worth of grades at once and
    answers with a Progress object to poll — so a full course costs a handful of requests rather
    than one per student. Returns a list of human-readable problem descriptions (empty on
    complete success)."""
    problems: list[str] = []
    by_assignment: dict[str, list[GradeChange]] = {}
    for change in changes:
        by_assignment.setdefault(change.assignment_id, []).append(change)

    for assignment_id, group in by_assignment.items():
        payload: dict[str, str] = {}
        for change in group:
            payload[f"grade_data[{change.user_id}][posted_grade]"] = _fmt(change.local_score)
            if comments:
                comment = (store.get(course.id, assignment_id, change.user_id).get("comment")
                           or "").strip()
                if comment:
                    payload[f"grade_data[{change.user_id}][text_comment]"] = comment
        try:
            progress = client.post(
                f"/api/v1/courses/{course.id}/assignments/{assignment_id}/submissions/update_grades",
                data=payload,
            )
            state = client.await_progress(progress)
        except Exception as e:  # noqa: BLE001 - one assignment failing must not abort the rest
            problems.append(f"{group[0].assignment_name}: {type(e).__name__}: {e}")
            continue
        if state != "completed":
            problems.append(f"{group[0].assignment_name}: Canvas reported the job {state}")
            continue
        for change in group:
            store.mark_posted(course.id, assignment_id, change.user_id, change.local_score)

    return problems
