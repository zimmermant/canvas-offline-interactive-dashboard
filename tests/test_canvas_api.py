"""Tests for the Canvas-specific parts of the API and discovery layers.

These cover the three places where Canvas differs from Blackboard in a way that fails
silently if it's wrong: Link-header pagination (a missed `rel="next"` just truncates the
roster), rate-limit classification (Canvas throttles with a 403, so a naive retry would hammer
a genuine permission error five times), and the submission_history flattening that makes each
resubmission a distinct attempt.
"""
import unittest
from types import SimpleNamespace

from canvasdash import discover
from canvasdash.api import CanvasClient, _is_rate_limited, _next_link
from canvasdash.config import Config


def _resp(status=200, headers=None, payload=None, text=""):
    return SimpleNamespace(status_code=status, headers=headers or {}, ok=200 <= status < 300,
                           text=text, url="", json=lambda: payload)


class NextLinkTest(unittest.TestCase):
    def test_returns_the_next_page_url(self):
        r = _resp(headers={"Link": (
            '<https://canvas.example.edu/api/v1/courses?page=1>; rel="current",'
            '<https://canvas.example.edu/api/v1/courses?page=2>; rel="next",'
            '<https://canvas.example.edu/api/v1/courses?page=9>; rel="last"')})
        self.assertEqual(_next_link(r), "https://canvas.example.edu/api/v1/courses?page=2")

    def test_none_on_the_last_page(self):
        r = _resp(headers={"Link": (
            '<https://canvas.example.edu/api/v1/courses?page=9>; rel="current",'
            '<https://canvas.example.edu/api/v1/courses?page=1>; rel="first"')})
        self.assertIsNone(_next_link(r))

    def test_none_when_header_absent(self):
        self.assertIsNone(_next_link(_resp()))

    def test_header_name_is_case_insensitive(self):
        # RFC 7230 says header names are case-insensitive; Canvas's docs call this out.
        r = _resp(headers={"link": '<https://c.edu/api/v1/x?page=2>; rel="next"'})
        self.assertEqual(_next_link(r), "https://c.edu/api/v1/x?page=2")

    def test_rel_value_may_be_unquoted(self):
        r = _resp(headers={"Link": "<https://c.edu/api/v1/x?page=2>; rel=next"})
        self.assertEqual(_next_link(r), "https://c.edu/api/v1/x?page=2")


class RateLimitTest(unittest.TestCase):
    def test_403_with_marker_is_throttling(self):
        self.assertTrue(_is_rate_limited(_resp(403, text="403 Forbidden (Rate Limit Exceeded)")))

    def test_bare_403_is_a_permission_error_not_throttling(self):
        # This is the one that matters: retrying a real permission denial wastes five requests
        # and buries the actual cause.
        self.assertFalse(_is_rate_limited(_resp(403, text="user not authorized")))

    def test_429_is_throttling(self):
        self.assertTrue(_is_rate_limited(_resp(429)))

    def test_success_is_not_throttling(self):
        self.assertFalse(_is_rate_limited(_resp(200)))


class _PagingSession:
    """A session that answers a fixed script of (payload, next_url) pages."""

    def __init__(self, pages):
        self.pages = pages
        self.calls: list[tuple] = []

    def get(self, url, headers=None, params=None, timeout=None):
        self.calls.append((url, params))
        payload, next_url = self.pages[len(self.calls) - 1]
        headers_out = {"Link": f'<{next_url}>; rel="next"'} if next_url else {}
        return _resp(headers=headers_out, payload=payload)


class GetAllTest(unittest.TestCase):
    def _client(self, pages):
        cfg = Config(domain="canvas.example.edu", access_token="tok")
        session = _PagingSession(pages)
        return CanvasClient(cfg, session=session), session

    def test_follows_link_header_across_pages(self):
        nxt = "https://canvas.example.edu/api/v1/courses?page=2&per_page=100"
        client, session = self._client([([{"id": 1}, {"id": 2}], nxt), ([{"id": 3}], None)])
        self.assertEqual([c["id"] for c in client.get_all("/api/v1/courses")], [1, 2, 3])
        self.assertEqual(len(session.calls), 2)

    def test_requests_a_full_page_and_then_trusts_the_link_url(self):
        nxt = "https://canvas.example.edu/api/v1/courses?page=2&per_page=100"
        client, session = self._client([([{"id": 1}], nxt), ([], None)])
        client.get_all("/api/v1/courses")
        first_url, first_params = session.calls[0]
        self.assertEqual(first_url, "https://canvas.example.edu/api/v1/courses")
        self.assertEqual(first_params["per_page"], 100)
        # Canvas's next URL already carries every parameter, so it must be re-issued bare.
        self.assertEqual(session.calls[1], (nxt, None))

    def test_single_page_returns_everything(self):
        client, _ = self._client([([{"id": 7}], None)])
        self.assertEqual(client.get_all("/api/v1/courses"), [{"id": 7}])


class AuthHeaderScopeTest(unittest.TestCase):
    """The bearer token goes to Canvas and nowhere else — attachment URLs redirect to
    pre-signed cloud storage, which rejects an unexpected Authorization header."""

    def setUp(self):
        cfg = Config(domain="canvas.example.edu", access_token="secret-token")
        self.client = CanvasClient(cfg, session=_PagingSession([]))

    def test_token_is_sent_to_our_canvas_host(self):
        h = self.client._auth_header("https://canvas.example.edu/api/v1/courses")
        self.assertEqual(h, {"Authorization": "Bearer secret-token"})

    def test_token_is_withheld_from_other_hosts(self):
        h = self.client._auth_header("https://inst-fs-iad-prod.inscloudgate.net/files/abc")
        self.assertEqual(h, {})


class AttemptFlatteningTest(unittest.TestCase):
    def test_submission_history_becomes_the_attempt_list(self):
        sub = {"assignment_id": 1, "user_id": 9, "submission_history": [
            {"attempt": 1, "submitted_at": "2026-09-01T10:00:00Z", "workflow_state": "submitted"},
            {"attempt": 2, "submitted_at": "2026-09-03T10:00:00Z", "workflow_state": "submitted"},
        ]}
        self.assertEqual([a["attempt"] for a in discover.get_attempts(sub)], [1, 2])

    def test_unsubmitted_placeholder_yields_no_attempts(self):
        # Canvas returns a row for every enrolled student whether or not they submitted.
        sub = {"assignment_id": 1, "user_id": 9, "workflow_state": "unsubmitted",
               "submitted_at": None, "submission_history": [
                   {"attempt": None, "submitted_at": None, "workflow_state": "unsubmitted"}]}
        self.assertEqual(discover.get_attempts(sub), [])

    def test_submission_without_history_is_its_own_attempt(self):
        sub = {"attempt": 1, "submitted_at": "2026-09-01T10:00:00Z", "workflow_state": "submitted"}
        self.assertEqual(len(discover.get_attempts(sub)), 1)

    def test_attempt_key_distinguishes_resubmissions(self):
        first = discover.attempt_key("12", "34", "9", {"attempt": 1})
        second = discover.attempt_key("12", "34", "9", {"attempt": 2})
        self.assertNotEqual(first, second)
        self.assertEqual(first, "12:34:9:1")


class LateAndMissingTest(unittest.TestCase):
    def test_canvas_late_flag_wins(self):
        # Canvas accounts for per-student due dates and late policies; trust it over our own
        # arithmetic, which only knows the assignment's base due date.
        from canvasdash.util import parse_dt
        due = parse_dt("2026-09-10T04:00:00Z")
        submitted = parse_dt("2026-09-01T10:00:00Z")   # would look on time to us
        self.assertTrue(discover.is_late({"late": True}, due, submitted))
        self.assertFalse(discover.is_late({"late": False}, due, parse_dt("2026-09-30T10:00:00Z")))

    def test_falls_back_to_comparing_dates(self):
        from canvasdash.util import parse_dt
        due = parse_dt("2026-09-10T04:00:00Z")
        self.assertTrue(discover.is_late({}, due, parse_dt("2026-09-11T10:00:00Z")))
        self.assertFalse(discover.is_late({}, due, parse_dt("2026-09-09T10:00:00Z")))


class RosterTest(unittest.TestCase):
    class _Client:
        def __init__(self, users):
            self.users = users

        def get_all(self, path, params=None):
            return self.users

    def test_test_student_is_excluded(self):
        # Canvas seeds every course with a Student View user; counting it would show a
        # permanently-missing phantom in every assignment.
        client = self._Client([
            {"id": 1, "name": "Jane Doe", "sortable_name": "Doe, Jane", "login_id": "jdoe"},
            {"id": 2, "name": "Test Student", "sortable_name": "Student, Test"},
        ])
        roster = discover.get_student_roster(client, "12345")
        self.assertEqual(list(roster), ["1"])

    def test_names_come_from_sortable_name(self):
        client = self._Client([
            {"id": 1, "name": "Jane Doe", "sortable_name": "Doe, Jane",
             "login_id": "jdoe", "email": "jdoe@example.edu"},
        ])
        info = discover.get_student_roster(client, "12345")["1"]
        self.assertEqual((info.family, info.given, info.username), ("Doe", "Jane", "jdoe"))
        self.assertEqual(info.label, "Doe_Jane_jdoe")

    def test_username_falls_back_when_login_id_is_withheld(self):
        # Canvas only returns login_id with sufficient permission.
        client = self._Client([{"id": 42, "name": "Ann Lee", "sortable_name": "Lee, Ann"}])
        self.assertEqual(discover.get_student_roster(client, "1")["42"].username, "42")


class EmailFallbackTest(unittest.TestCase):
    def test_email_is_synthesized_from_login_id(self):
        names = discover.NameResolver(email_domain="g.example.edu")
        names.add_roster({"1": discover.NameInfo(family="Doe", given="Jane", username="jdoe")})
        self.assertEqual(names.resolve("1").email, "jdoe@g.example.edu")

    def test_real_email_is_left_alone(self):
        names = discover.NameResolver(email_domain="g.example.edu")
        names.add_roster({"1": discover.NameInfo(family="Doe", given="Jane", username="jdoe",
                                                 email="jane.doe@example.edu")})
        self.assertEqual(names.resolve("1").email, "jane.doe@example.edu")

    def test_unknown_student_still_resolves(self):
        # Someone who submitted and then dropped: show the id rather than losing their work.
        names = discover.NameResolver()
        self.assertEqual(names.resolve("999").username, "999")


class TermFilterTest(unittest.TestCase):
    class _Client:
        def __init__(self, courses):
            self.courses = courses

        def get_all(self, path, params=None):
            return self.courses

    def _courses(self):
        return self._Client([
            {"id": 1, "name": "Physics I", "course_code": "PHYS-201",
             "term": {"id": 7, "name": "Fall 2026 Undergraduate"}},
            {"id": 2, "name": "Physics II", "course_code": "PHYS-202",
             "term": {"id": 8, "name": "Spring 2027"}},
        ])

    def test_term_name_substring_matches(self):
        cfg = Config(domain="c.edu", access_token="t", term_filter=["Fall 2026"])
        found = discover.list_instructor_courses(self._courses(), cfg)
        self.assertEqual([c.code for c in found], ["PHYS-201"])

    def test_no_filter_returns_everything(self):
        cfg = Config(domain="c.edu", access_token="t")
        self.assertEqual(len(discover.list_instructor_courses(self._courses(), cfg)), 2)

    def test_course_filter_matches_id_or_code(self):
        cfg = Config(domain="c.edu", access_token="t", course_filter=["PHYS-202"])
        found = discover.list_instructor_courses(self._courses(), cfg)
        self.assertEqual([c.id for c in found], ["2"])


class AssignmentFilterTest(unittest.TestCase):
    class _Client:
        def __init__(self, assignments):
            self.assignments = assignments

        def get_all(self, path, params=None):
            return self.assignments

    def test_only_published_submittable_assignments_are_watched(self):
        client = self._Client([
            {"id": 1, "name": "HW 1", "published": True, "submission_types": ["online_upload"]},
            {"id": 2, "name": "Draft", "published": False, "submission_types": ["online_upload"]},
            {"id": 3, "name": "Attendance", "published": True, "submission_types": ["on_paper"]},
            {"id": 4, "name": "Notes", "published": True, "submission_types": ["not_graded"]},
            {"id": 5, "name": "Essay", "published": True,
             "submission_types": ["online_text_entry", "online_upload"]},
        ])
        kept = [a["name"] for a in discover.list_assignments(client, "12345")]
        self.assertEqual(kept, ["HW 1", "Essay"])


if __name__ == "__main__":
    unittest.main()
