"""Regression tests for how downloaded submission files are named.

On Canvas the attachment's ``display_name`` is the student's actual filename, so it is the
primary source for the on-disk name — the download response's ``Content-Disposition`` is only
a backstop for an attachment that arrives without one. These tests pin both paths, plus the
things that depend on getting the extension right (the ``_nocomments`` copy) and the
skip-unchanged-file behavior that keeps a re-run quiet.
"""
import tempfile
import unittest
from pathlib import Path

from canvasdash.discover import Course, NameInfo
from canvasdash.download import process_attempt
from canvasdash.state import State

NB = (
    '{"cells":[{"cell_type":"code","source":["import numpy as np  # comment\\n",'
    '"x = 1\\n"]},{"cell_type":"markdown","source":["# a heading"]}],'
    '"metadata":{"kernelspec":{"language":"python","name":"python3"}},'
    '"nbformat":4,"nbformat_minor":5}'
)


class _CanvasClient:
    """Stands in for ``canvasdash.api.CanvasClient``: ``download_to`` writes the bytes and
    returns ``(sha, name_from_content_disposition_or_None)``."""

    def __init__(self, real_name, content):
        self.real_name = real_name
        self.content = content
        self.requested: list[str] = []

    def download_to(self, url, dest):
        from canvasdash.util import sha256_bytes
        self.requested.append(url)
        Path(dest).write_bytes(self.content)
        return sha256_bytes(self.content), self.real_name


def _attempt(display_name, *, attachment_id="4471", body="", url=""):
    """A Canvas submission (or submission_history entry) carrying one attachment."""
    attachment = {"id": attachment_id, "url": f"https://canvas.example.edu/files/{attachment_id}/download"}
    if display_name is not None:
        attachment["display_name"] = display_name
    return {"attempt": 1, "submitted_at": "2026-09-08T15:35:05Z", "workflow_state": "submitted",
            "attachments": [attachment], "body": body, "url": url}


class DownloadNamingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = Path(self.tmp) / "out"
        self.state = State(Path(self.tmp) / "state.json")
        self.course = Course(id="12345", name="PHYS 397 Research", code="PHYS-397-2")
        self.name = NameInfo(family="EngelhardtTest", given="LarryTest", username="larrytest")

    def _run(self, display_name, real_name, content=b'{"cells":[],"nbformat":4}', key="12345:1:9:1"):
        client = _CanvasClient(real_name, content)
        return process_attempt(client, self.course, "Assignment 1 - Test",
                               _attempt(display_name), self.name, self.state, self.out,
                               strip_docstrings=True, attempt_key=key)

    def test_display_name_is_used_for_the_on_disk_name(self):
        saved = self._run("Animations with Matplotlib.ipynb", None)
        names = [s.filename for s in saved]
        self.assertIn("EngelhardtTest_LarryTest_larrytest_Animations with Matplotlib.ipynb", names)

    def test_display_name_wins_over_content_disposition(self):
        # Canvas's display_name is authoritative; a differing header must not override it.
        saved = self._run("hw3.ipynb", "internal-storage-key")
        names = [s.filename for s in saved]
        self.assertTrue(any(n.endswith("hw3.ipynb") for n in names), names)
        self.assertFalse(any("internal-storage-key" in n for n in names),
                         f"the Content-Disposition name leaked into a filename: {names}")

    def test_falls_back_to_content_disposition_without_display_name(self):
        saved = self._run(None, "Homework 3.pdf", b"%PDF-1.4 data")
        self.assertIn("EngelhardtTest_LarryTest_larrytest_Homework 3.pdf",
                      [s.filename for s in saved])

    def test_extension_present_enables_nocomments_copy(self):
        saved = self._run("hw.ipynb", None, NB.encode())
        names = [s.filename for s in saved]
        self.assertTrue(any(n.endswith("hw.ipynb") for n in names))
        self.assertTrue(any(n.endswith("hw_nocomments.ipynb") for n in names),
                        "the _nocomments copy did not get generated (extension lost?)")

    def test_file_actually_written_with_correct_bytes(self):
        self._run("data.bin", None, b"\x00\x01\x02hello")
        f = next((self.out).rglob("*data.bin"))
        self.assertEqual(f.read_bytes(), b"\x00\x01\x02hello")

    def test_second_run_skips_identical_file(self):
        self._run("hw.ipynb", None, NB.encode())
        saved2 = self._run("hw.ipynb", None, NB.encode())
        original = [s for s in saved2 if s.filename.endswith("hw.ipynb")]
        self.assertTrue(original and original[0].skipped,
                        "an unchanged file should be skipped on the second run")

    def test_resubmission_is_a_separate_attempt_and_downloads_again(self):
        # Canvas reuses one submission object and bumps `attempt`, so the state key must too —
        # otherwise a resubmission would look "already downloaded" and never be reported.
        self._run("hw.ipynb", None, NB.encode(), key="12345:1:9:1")
        saved2 = self._run("hw.ipynb", None, b'{"cells":[],"nbformat":4}', key="12345:1:9:2")
        changed = [s for s in saved2 if "__changed_" in s.filename]
        self.assertTrue(changed, "a resubmission with new content should be kept alongside")


class SubmissionBodyTest(unittest.TestCase):
    """Text and URL submissions carry no attachment, but still need to land on disk."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.out = Path(self.tmp) / "out"
        self.state = State(Path(self.tmp) / "state.json")
        self.course = Course(id="12345", name="PHYS 220", code="PHYS-220")
        self.name = NameInfo(family="Doe", given="Jane", username="jdoe")

    def _process(self, attempt, key="12345:2:7:1"):
        client = _CanvasClient(None, b"")
        return process_attempt(client, self.course, "Reflection", attempt, self.name,
                               self.state, self.out, attempt_key=key)

    def test_text_entry_is_saved_as_flattened_plain_text(self):
        # Paragraphs stay separated by a blank line; a <br> is a single newline; entities decode.
        attempt = {"attempt": 1, "submitted_at": "2026-09-08T15:35:05Z",
                   "workflow_state": "submitted", "attachments": [],
                   "body": "<p>First line<br>still first</p><p>Second &amp; last</p>"}
        saved = self._process(attempt)
        path = Path(next(s.path for s in saved if s.filename.endswith("_submission_text.txt")))
        self.assertEqual(path.read_text(), "First line\nstill first\n\nSecond & last")

    def test_attachment_only_submission_writes_no_text_file(self):
        attempt = _attempt("hw.pdf", body="")
        saved = self._process(attempt, key="12345:2:7:2")
        self.assertFalse(any(s.filename.endswith("_submission_text.txt") for s in saved))

    def test_url_submission_is_recorded(self):
        attempt = {"attempt": 1, "submitted_at": "2026-09-08T15:35:05Z",
                   "workflow_state": "submitted", "attachments": [],
                   "url": "https://colab.research.google.com/drive/abc123"}
        saved = self._process(attempt, key="12345:2:7:3")
        path = Path(next(s.path for s in saved if s.filename.endswith("_submitted_url.txt")))
        self.assertIn("colab.research.google.com/drive/abc123", path.read_text())


if __name__ == "__main__":
    unittest.main()
