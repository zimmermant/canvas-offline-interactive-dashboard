"""End-to-end smoke test of the whole pipeline against the demo's fake Canvas.

This is the only test that exercises discover -> download -> main -> render together, so it is
what catches a break in the seams between them (a wrong field name, a mis-keyed state entry, a
download that writes the wrong bytes) that the narrower unit tests would miss.

It reuses `demo/demo_run.py`'s FakeClient, but with its own temp output directory and the
opener disabled, so it never touches the real demo folder or a listening socket.
"""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "demo"))

import demo_run as D  # noqa: E402  - path set up above

from canvasdash import main as M  # noqa: E402
from canvasdash.config import Config  # noqa: E402


class DemoPipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp = TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.config = Config(
            domain="canvas.example.edu", access_token="demo-token",
            output_dir=root / "out", data_dir=root / "data",
            opener_port=0,            # no listening socket in a test run
            student_photos=False,     # avatars are exercised by the demo, not needed here
            launch_prompt=False,
        )
        cls.dashboard = M.run(cls.config, open_dashboard=False, client=D.FakeClient())
        cls.html = Path(cls.dashboard).read_text()
        cls.hw11 = (cls.config.output_dir / "DEMO - PHYS 220 Computational Methods"
                    / "Homework 11")

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_dashboard_is_written(self):
        self.assertTrue(Path(self.dashboard).exists())
        self.assertIn("Canvas Offline Interactive Dashboard", self.html)

    def test_run_reports_no_errors(self):
        # main collects per-course/per-student failures instead of raising; an empty run
        # should surface none of them.
        self.assertNotIn("could not download", self.html)

    def test_files_land_under_course_and_assignment_with_the_name_prefix(self):
        self.assertTrue(self.hw11.is_dir(), f"missing {self.hw11}")
        self.assertTrue((self.hw11 / "Adams_Amy_aadams_hw11.py").exists())
        self.assertTrue((self.hw11 / "Adams_Amy_aadams_plot.png").exists())

    def test_downloaded_bytes_match_their_declared_type(self):
        # Regression: the demo picks content by attachment id, and a bad URL parse silently
        # wrote Python source into every .png.
        png = (self.hw11 / "Adams_Amy_aadams_plot.png").read_bytes()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n", "a .png was written with non-PNG bytes")
        py = (self.hw11 / "Adams_Amy_aadams_hw11.py").read_text()
        self.assertIn("def projectile_range", py)

    def test_nocomments_copy_is_generated_for_python(self):
        stripped = (self.hw11 / "Adams_Amy_aadams_hw11_nocomments.py").read_text()
        self.assertIn("def projectile_range", stripped)
        self.assertNotIn("# range formula", stripped)

    def test_missing_students_are_reported(self):
        self.assertIn("Garcia, Gina", self.html)
        self.assertIn("Jones, Jack", self.html)
        # ...and they have nothing on disk for the assignment they skipped.
        self.assertFalse(list(self.hw11.glob("Garcia_*")))

    def test_late_submitter_is_separated_from_on_time(self):
        late_section = self.html[self.html.index("id='sec-late'"):]
        late_section = late_section[:late_section.find("<h2", 10)]
        self.assertIn("Ito, Iris", late_section)
        self.assertNotIn("Adams, Amy", late_section)

    def test_resubmission_keeps_both_files_with_their_own_flags(self):
        # Harris submitted the .py on time and the .png after the deadline (two attempts on one
        # Canvas submission). He belongs in the on-time table, with the .png still flagged late.
        new_section = self.html[self.html.index("id='sec-new'"):]
        new_section = new_section[:new_section.find("<h2", 10)]
        self.assertIn("Harris, Hank", new_section)
        self.assertIn("this file was submitted late", new_section)
        self.assertTrue((self.hw11 / "Harris_Hank_hharris_hw11.py").exists())
        self.assertTrue((self.hw11 / "Harris_Hank_hharris_plot.png").exists())

    def test_second_run_finds_nothing_new(self):
        # State is keyed per attempt; re-running must not re-report or re-download anything.
        dashboard2 = M.run(self.config, open_dashboard=False, client=D.FakeClient())
        html2 = Path(dashboard2).read_text()
        new_section = html2[html2.index("id='sec-new'"):]
        new_section = new_section[:new_section.find("<h2", 10)]
        self.assertNotIn("Adams, Amy", new_section,
                         "an already-downloaded submission was reported as new again")

    def test_status_grid_covers_every_course(self):
        for course in ("PHYS 220", "PHYS 401", "PHYS 406"):
            self.assertIn(course, self.html)


class GeneratedPagesAreSafeTest(unittest.TestCase):
    """The load-bearing rule from docs/GRADEBOOK.md §0: a page this tool generates must never
    hold a Canvas token or call a Canvas endpoint. Grading in the browser writes to the local
    companion and stops there; publishing is the separate, confirmed `--post-grades` command.

    This runs with the companion *enabled* so the grading JS is actually emitted — that's the
    configuration where a leak would happen.
    """

    TOKEN = "7~AbCdEfGhIjKlMnOpQrStUvWxYz0123456789supersecret"

    @classmethod
    def setUpClass(cls):
        cls._tmp = TemporaryDirectory()
        root = Path(cls._tmp.name)
        cls.config = Config(
            domain="canvas.example.edu", access_token=cls.TOKEN,
            output_dir=root / "out", data_dir=root / "data",
            opener_port=8765, student_photos=False, launch_prompt=False,
        )
        M.run(cls.config, open_dashboard=False, client=D.FakeClient())
        cls.pages = list(root.rglob("*.html"))

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def test_pages_were_generated(self):
        self.assertGreater(len(self.pages), 10)

    def test_no_page_contains_the_canvas_token(self):
        leaks = [p.name for p in self.pages if self.TOKEN in p.read_text()]
        self.assertEqual(leaks, [], f"the Canvas access token leaked into: {leaks}")

    def test_no_page_calls_the_canvas_api(self):
        callers = [p.name for p in self.pages if "canvas.example.edu/api" in p.read_text()]
        self.assertEqual(callers, [], f"generated pages must not call Canvas: {callers}")

    def test_the_grading_ui_targets_the_local_companion(self):
        page = next(p for p in self.pages if p.name.startswith("a_"))
        text = page.read_text()
        self.assertIn("127.0.0.1:8765/grade", text)
        self.assertIn("cdDownloadCsv", text)   # CSV export works even without the companion


if __name__ == "__main__":
    unittest.main()
