"""Tests for the local gradebook: the store, the CSV export, and posting to Canvas.

The posting tests matter most. This is the tool's only write path, so the things worth pinning
are the ones that prevent an accidental or destructive write: it's off by default, it's a no-op
when Canvas already agrees, and it refuses to clobber a score somebody changed in Canvas.
"""
import csv
import io
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from canvasdash import main as M
from canvasdash.config import Config
from canvasdash.discover import Course, NameInfo, NameResolver
from canvasdash.grades import (
    GradeStore, assignment_column, plan_changes, post_changes, unpostable_reason,
    write_course_csv,
)


def _store(tmp) -> GradeStore:
    return GradeStore(Path(tmp) / "grades.json")


class GradeStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = _store(self.tmp.name)

    def test_score_round_trips_through_the_file(self):
        self.store.set_score("12", "34", "9", 18)
        reopened = GradeStore(self.store.path)
        self.assertEqual(reopened.get("12", "34", "9")["score"], 18.0)

    def test_comment_is_stored_alongside(self):
        self.store.set_score("12", "34", "9", 18, "nice work")
        self.assertEqual(self.store.get("12", "34", "9")["comment"], "nice work")

    def test_empty_score_clears_the_cell(self):
        self.store.set_score("12", "34", "9", 18)
        self.store.set_score("12", "34", "9", "")
        self.assertIsNone(self.store.get("12", "34", "9")["score"])

    def test_cells_are_independent(self):
        self.store.set_score("12", "34", "9", 18)
        self.store.set_score("12", "34", "10", 15)
        self.store.set_score("12", "35", "9", 20)
        self.assertEqual(self.store.scores_for("12", "34").keys(), {"9", "10"})
        self.assertEqual(self.store.get("12", "35", "9")["score"], 20.0)

    def test_a_concurrent_write_is_not_lost(self):
        # The companion and the morning run both hold a store; set_score re-reads first so the
        # other process's cell survives.
        other = GradeStore(self.store.path)
        self.store.set_score("12", "34", "9", 18)
        other.set_score("12", "34", "10", 15)
        final = GradeStore(self.store.path)
        self.assertEqual(final.get("12", "34", "9")["score"], 18.0)
        self.assertEqual(final.get("12", "34", "10")["score"], 15.0)

    def test_corrupt_file_does_not_crash(self):
        self.store.path.write_text("{ this is not json")
        self.assertEqual(GradeStore(self.store.path).get("12", "34", "9"), {})

    def test_file_is_owner_only(self):
        import os
        import stat
        self.store.set_score("12", "34", "9", 18)
        if os.name != "nt":   # POSIX perms are meaningless on Windows
            mode = stat.S_IMODE(self.store.path.stat().st_mode)
            self.assertEqual(mode, 0o600, "grades.json holds FERPA data and must be 0600")


class CsvExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = _store(self.tmp.name)
        self.course = Course(id="12", name="PHYS 220", code="PHYS-220")
        self.assignments = [("34", "Homework 11", 20)]
        self.students = [
            ("9", NameInfo(family="Doe", given="Jane", username="jdoe")),
            ("10", NameInfo(family="Roe", given="Rob", username="rroe")),
        ]

    def _rows(self):
        self.store.set_score("12", "34", "9", 18)
        path = write_course_csv(Path(self.tmp.name) / "out.csv", self.course,
                                self.assignments, self.students, self.store)
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.reader(f))

    def test_assignment_column_carries_the_canvas_id(self):
        # Without the id in parentheses, a Canvas import creates a *new* assignment instead of
        # matching the existing one — the single most important detail in the format.
        self.assertEqual(assignment_column("Homework 11", 2157599), "Homework 11 (2157599)")

    def test_header_and_points_possible_row(self):
        rows = self._rows()
        self.assertEqual(rows[0][:5], ["Student", "ID", "SIS User ID", "SIS Login ID", "Section"])
        self.assertEqual(rows[0][5], "Homework 11 (34)")
        self.assertEqual(rows[1][0], "    Points Possible")
        self.assertEqual(rows[1][5], "20")

    def test_student_rows_carry_scores_and_ids(self):
        rows = self._rows()
        jane = next(r for r in rows if r[0] == "Doe, Jane")
        self.assertEqual(jane[1], "9")          # Canvas user id — what the import matches on
        self.assertEqual(jane[3], "jdoe")
        self.assertEqual(jane[5], "18.0")

    def test_ungraded_student_gets_an_empty_cell(self):
        rows = self._rows()
        rob = next(r for r in rows if r[0] == "Roe, Rob")
        self.assertEqual(rob[5], "")


class _PostClient:
    """Records what would be sent to Canvas instead of sending it."""

    def __init__(self, progress_state="completed"):
        self.posts: list[tuple] = []
        self.progress_state = progress_state

    def post(self, path, data=None):
        self.posts.append((path, data))
        return {"id": 1, "workflow_state": "queued"}

    def await_progress(self, progress, timeout=120.0):
        return self.progress_state


class PlanAndPostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = _store(self.tmp.name)
        self.course = Course(id="12", name="PHYS 220", code="PHYS-220")
        self.assignments = [("34", "Homework 11", 20)]
        self.names = NameResolver()
        self.names.add_roster({"9": NameInfo(family="Doe", given="Jane", username="jdoe")})

    def _submissions(self, canvas_score):
        return {("34", "9"): {"assignment_id": 34, "user_id": 9, "score": canvas_score}}

    def test_a_new_score_is_a_change(self):
        self.store.set_score("12", "34", "9", 18)
        changes = plan_changes(self.store, self.course, self.assignments,
                               self._submissions(None), self.names)
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].local_score, 18.0)
        self.assertIsNone(changes[0].canvas_score)

    def test_a_matching_score_is_not_a_change(self):
        # This is what makes re-running --post-grades a no-op instead of a re-post.
        self.store.set_score("12", "34", "9", 18)
        changes = plan_changes(self.store, self.course, self.assignments,
                               self._submissions(18.0), self.names)
        self.assertEqual(changes, [])

    def test_a_cleared_local_score_is_not_pushed(self):
        # Deleting a grade in Canvas is destructive and never implied by blanking a local box.
        self.store.set_score("12", "34", "9", 18)
        self.store.set_score("12", "34", "9", "")
        changes = plan_changes(self.store, self.course, self.assignments,
                               self._submissions(18.0), self.names)
        self.assertEqual(changes, [])

    def test_drift_is_detected_when_canvas_changed_after_our_post(self):
        self.store.set_score("12", "34", "9", 18)
        self.store.mark_posted("12", "34", "9", 18)
        self.store.set_score("12", "34", "9", 19)          # instructor revises locally
        changes = plan_changes(self.store, self.course, self.assignments,
                               self._submissions(17.0),     # ...but somebody edited Canvas too
                               self.names)
        self.assertTrue(changes[0].drifted)

    def test_no_drift_when_canvas_still_holds_what_we_posted(self):
        self.store.set_score("12", "34", "9", 18)
        self.store.mark_posted("12", "34", "9", 18)
        self.store.set_score("12", "34", "9", 19)
        changes = plan_changes(self.store, self.course, self.assignments,
                               self._submissions(18.0), self.names)
        self.assertFalse(changes[0].drifted)

    def test_post_sends_one_bulk_request_per_assignment(self):
        self.names.add_roster({"10": NameInfo(family="Roe", given="Rob", username="rroe")})
        self.store.set_score("12", "34", "9", 18, "good")
        self.store.set_score("12", "34", "10", 15)
        subs = {("34", "9"): {"score": None}, ("34", "10"): {"score": None}}
        changes = plan_changes(self.store, self.course, self.assignments, subs, self.names)
        client = _PostClient()
        problems = post_changes(client, self.course, changes, self.store)

        self.assertEqual(problems, [])
        self.assertEqual(len(client.posts), 1, "two students should be one bulk request")
        path, data = client.posts[0]
        self.assertEqual(path, "/api/v1/courses/12/assignments/34/submissions/update_grades")
        self.assertEqual(data["grade_data[9][posted_grade]"], "18")
        self.assertEqual(data["grade_data[10][posted_grade]"], "15")
        self.assertEqual(data["grade_data[9][text_comment]"], "good")

    def test_post_records_what_it_sent(self):
        self.store.set_score("12", "34", "9", 18)
        changes = plan_changes(self.store, self.course, self.assignments,
                               self._submissions(None), self.names)
        post_changes(_PostClient(), self.course, changes, self.store)
        self.assertEqual(self.store.get("12", "34", "9")["posted_score"], 18.0)
        # ...and a second pass now finds nothing to do.
        self.assertEqual(
            plan_changes(self.store, self.course, self.assignments,
                         self._submissions(18.0), self.names), [])

    def test_a_failed_progress_is_reported_and_not_recorded_as_posted(self):
        self.store.set_score("12", "34", "9", 18)
        changes = plan_changes(self.store, self.course, self.assignments,
                               self._submissions(None), self.names)
        problems = post_changes(_PostClient(progress_state="failed"), self.course,
                                changes, self.store)
        self.assertTrue(problems)
        self.assertNotIn("posted_score", self.store.get("12", "34", "9"))


class UnpostableTest(unittest.TestCase):
    def test_anonymous_and_moderated_assignments_are_refused(self):
        self.assertIn("anonymous", unpostable_reason({"anonymous_grading": True}))
        self.assertIn("moderated", unpostable_reason({"moderated_grading": True}))

    def test_an_ordinary_assignment_is_postable(self):
        self.assertEqual(unpostable_reason({"id": 1, "name": "HW"}), "")


class PostGradesCommandTest(unittest.TestCase):
    """The CLI gate. These are the checks that stand between a typo and a real gradebook."""

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.config = Config(domain="canvas.example.edu", access_token="t",
                             output_dir=root / "out", data_dir=root / "data")
        GradeStore(self.config.grades_path).set_score("12", "34", "9", 18)

    def test_refuses_when_posting_is_disabled(self):
        buf = io.StringIO()
        import contextlib
        with contextlib.redirect_stderr(buf):
            rc = M.post_grades(self.config, "__ALL__", client=_PostClient())
        self.assertEqual(rc, 1)
        self.assertIn("allow_grade_posting", buf.getvalue())

    def test_disabled_check_happens_before_any_network_call(self):
        client = _PostClient()
        import contextlib
        with contextlib.redirect_stderr(io.StringIO()):
            M.post_grades(self.config, "__ALL__", client=client)
        self.assertEqual(client.posts, [])


if __name__ == "__main__":
    unittest.main()
