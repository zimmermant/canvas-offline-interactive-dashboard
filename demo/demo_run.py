#!/usr/bin/env python3
"""Self-contained DEMO of the Canvas Offline Dashboard for showing colleagues.

Generates a synthetic set of courses — NO real Canvas data — then runs the real pipeline:
the 2-button dialog, the download of the "new" submissions, and the morning dashboard opened in
Safari. Three fictional courses; only ONE has an assignment due last night (Homework 11, with
files: .py, its comment-stripped copy, and a .png plot). The other two courses show only past
submissions, so they populate the status grids at the bottom (a realistic multi-course view).
Each course's "Online Gradebook" button points at a real course so it works in the demo.

Run:  python3 demo/demo_run.py   (or click the "Canvas Offline Dashboard (Demo)" app in the Dock)
"""
from __future__ import annotations

import base64
import datetime
import io
import re
import shutil
import sys
from pathlib import Path

# This script lives in demo/, so put the project root (its parent) on the path to import canvasdash.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from canvasdash import main as M
from canvasdash.config import Config
from canvasdash.state import State
from canvasdash.util import sanitize, sha256_file

_now = datetime.datetime.now(datetime.timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


# (uid, family, given, login_id)
STUDENTS = [
    ("101", "Adams", "Amy", "aadams"), ("102", "Brown", "Ben", "bbrown"),
    ("103", "Carter", "Cara", "ccarter"), ("104", "Davis", "Dan", "ddavis"),
    ("105", "Evans", "Erin", "eevans"), ("106", "Frank", "Fred", "ffrank"),
    ("107", "Garcia", "Gina", "ggarcia"), ("108", "Harris", "Hank", "hharris"),
    ("109", "Ito", "Iris", "iito"), ("110", "Jones", "Jack", "jjones"),
]

# "new": True gives the course a Homework <past+1> due last night; others are past-only.
COURSES = [
    {"id": "21575", "name": "DEMO - PHYS 220 Computational Methods", "code": "DEMO-220",
     "past": 10, "new": True},
    {"id": "21555", "name": "DEMO - PHYS 401 Quantum Mechanics", "code": "DEMO-401",
     "past": 6, "new": False},
    {"id": "21591", "name": "DEMO - PHYS 406 Adv Computational Phys", "code": "DEMO-406",
     "past": 5, "new": False},
]

_NEW_DUE = _iso((_now - datetime.timedelta(days=1)).replace(hour=23, minute=59))
_NEW_ONTIME = _iso((_now - datetime.timedelta(days=1)).replace(hour=20, minute=0))
_NEW_LATE = _iso(_now.replace(hour=6, minute=0))

_DEMO_PY = (
    "#!/usr/bin/env python3\n"
    "# Homework 11 - projectile range\n"
    "import math\n\n"
    "G = 9.81  # gravitational acceleration (m/s^2)\n\n"
    "def projectile_range(v0, angle_deg):\n"
    '    """Return the horizontal range of a projectile launched over flat ground."""\n'
    "    angle = math.radians(angle_deg)          # convert to radians\n"
    "    return v0 ** 2 * math.sin(2 * angle) / G  # range formula\n\n"
    'print("Range:", projectile_range(20, 45), "meters")\n'
)
_FALLBACK_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
_PLOT_CACHE = None

_DEMO_HOST = "https://canvas.example.edu"


def _past_due(i):
    return _iso((_now - datetime.timedelta(days=(12 - i))).replace(hour=23, minute=59))


def _plot_png_bytes() -> bytes:
    """A real matplotlib plot PNG (generated once, then cached). Falls back to a tiny PNG."""
    global _PLOT_CACHE
    if _PLOT_CACHE is not None:
        return _PLOT_CACHE
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
        fig, ax = plt.subplots(figsize=(4.6, 3.2))
        x = np.linspace(0, 4 * np.pi, 300)
        ax.plot(x, np.sin(x), label="sin(x)")
        ax.plot(x, np.sin(x) * np.exp(-x / 10), label="damped")
        ax.set_title("Homework 11 - demo plot")
        ax.set_xlabel("x")
        ax.set_ylabel("amplitude")
        ax.legend()
        ax.grid(True, alpha=0.3)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=110, bbox_inches="tight")
        plt.close(fig)
        _PLOT_CACHE = buf.getvalue()
    except Exception:
        _PLOT_CACHE = _FALLBACK_PNG
    return _PLOT_CACHE


def _course_by_id(cid):
    for c in COURSES:
        if c["id"] == cid:
            return c
    return None


def _assignments_for(cid):
    """Canvas Assignment objects for one demo course."""
    c = _course_by_id(cid)
    out = [{"id": int(f"{cid}{i:02d}"), "name": f"Homework {i}", "published": True,
            "submission_types": ["online_upload"], "points_possible": 20,
            "due_at": _past_due(i)}
           for i in range(1, c["past"] + 1)]
    if c["new"]:
        out.append({"id": int(f"{cid}99"), "name": f"Homework {c['past'] + 1}", "published": True,
                    "submission_types": ["online_upload"], "points_possible": 20,
                    "due_at": _NEW_DUE})
    return out


def _attachment(kind, aid, uid, attempt):
    """A Canvas attachment record. The demo's file ids double as a content selector."""
    name = "plot.png" if kind == "png" else ("hw%s.py" % kind if kind.isdigit() else "hw11.py")
    fid = f"{aid}-{uid}-{attempt}-{kind}"
    return {"id": fid, "display_name": name, "filename": name,
            "content-type": "image/png" if kind == "png" else "text/x-python",
            "url": f"{_DEMO_HOST}/files/{fid}/download?verifier=demo"}


def _attempt_record(aid, uid, attempt, submitted_at, late, attachments):
    return {"assignment_id": aid, "user_id": int(uid), "attempt": attempt,
            "submitted_at": submitted_at, "workflow_state": "submitted",
            "submission_type": "online_upload", "late": late, "missing": False,
            "attachments": attachments, "body": None, "url": None}


class FakeClient:
    """Stands in for CanvasClient: same method surface, synthetic Canvas-shaped JSON."""

    def get(self, path, params=None):
        if path == "/api/v1/users/self":
            return {"id": 1, "name": "Demo Instructor", "login_id": "demo"}
        return None

    def get_all(self, path, params=None):
        if path == "/api/v1/courses":
            return [{"id": int(c["id"]), "name": c["name"], "course_code": c["code"],
                     "workflow_state": "available",
                     "term": {"id": 9, "name": "Fall 2026"}} for c in COURSES]
        m = re.match(r"/api/v1/courses/([^/]+)/assignments$", path)
        if m:
            return _assignments_for(m.group(1))
        m = re.match(r"/api/v1/courses/([^/]+)/users$", path)
        if m:
            return [{"id": int(u), "name": f"{giv} {fam}", "sortable_name": f"{fam}, {giv}",
                     "login_id": un, "email": f"{un}@g.fmarion.edu",
                     "avatar_url": f"{_DEMO_HOST}/avatars/{u}"}
                    for u, fam, giv, un in STUDENTS]
        m = re.match(r"/api/v1/courses/([^/]+)/students/submissions$", path)
        if m:
            return self._submissions(m.group(1))
        return []

    def _submissions(self, cid):
        out = []
        for asg in _assignments_for(cid):
            aid = asg["id"]
            is_new = str(aid).endswith("99")
            for idx, (u, _, _, _) in enumerate(STUDENTS):
                history = self._history(aid, u, idx, is_new)
                if not history:
                    # Canvas still returns a row for a student who submitted nothing.
                    out.append({"assignment_id": aid, "user_id": int(u), "attempt": None,
                                "submitted_at": None, "workflow_state": "unsubmitted",
                                "late": False, "missing": True, "attachments": [],
                                "submission_history": []})
                    continue
                latest = dict(history[-1])
                latest["submission_history"] = history
                out.append(latest)
        return out

    def _history(self, aid, uid, idx, is_new):
        """The attempts one student made on one assignment (empty = never submitted)."""
        if is_new:
            if idx in (6, 9):
                return []                       # two missing (X): Gina Garcia + Jack Jones
            if idx == 7:
                # Hank Harris: TWO attempts — the .py on time, then the .png after the
                # deadline. This shows the per-file on-time (✓) / late (L) split within one
                # student's submission (his overall status stays on-time).
                return [
                    _attempt_record(aid, uid, 1, _NEW_ONTIME, False,
                                    [_attachment("py", aid, uid, 1)]),
                    _attempt_record(aid, uid, 2, _NEW_LATE, True,
                                    [_attachment("png", aid, uid, 2)]),
                ]
            late = idx == 8                     # Ito late; the rest on time
            ts = _NEW_LATE if late else _NEW_ONTIME
            return [_attempt_record(aid, uid, 1, ts, late,
                                    [_attachment("py", aid, uid, 1),
                                     _attachment("png", aid, uid, 1)])]

        i = int(str(aid)[-2:])
        if idx == 9 and i in (3, 7):
            return []                           # a couple of historical misses for realism
        late = idx == 2 and i == 5              # student 3 late on HW5
        ts = _iso((_now - datetime.timedelta(days=(12 - i))).replace(hour=6 if late else 20,
                                                                     minute=0))
        return [_attempt_record(aid, uid, 1, ts, late, [_attachment(str(i), aid, uid, 1)])]

    def download_to(self, url, dest):
        # The demo's attachment ids end in the content kind, so the URL selects the bytes.
        p = Path(dest)
        m = re.search(r"/files/([^/]+)/download", url)
        if m and m.group(1).endswith("-png"):
            p.write_bytes(_plot_png_bytes())
        else:
            p.write_text(_DEMO_PY)
        # (sha, name-from-Content-Disposition): the demo sends none, so the pipeline uses the
        # attachment's display_name — which is what Canvas actually does in practice.
        return sha256_file(p), None

    def get_avatar(self, avatar_url):
        # Demo never contacts Canvas. About 25% of the fictional students have a stock
        # headshot (bundled in demo/faces, so this stays offline); the rest fall back
        # to colored initials. These are stock faces, not real students.
        uid = (avatar_url or "").rsplit("/", 1)[-1]
        face = Path(__file__).resolve().parent / "faces" / f"_s{uid[-2:]}.jpg"
        if face.exists():
            return (face.read_bytes(), "image/jpeg")
        return None


def build_config() -> Config:
    real = Path.home() / ".canvasdash"
    demo = Path.home() / ".canvasdash_demo"
    demo.mkdir(parents=True, exist_ok=True)
    if (real / "opener.token").exists():
        shutil.copy(real / "opener.token", demo / "opener.token")
    return Config(
        domain="canvas.example.edu", access_token="demo-token",
        # Keep the demo fully under ~/.canvasdash_demo so it never touches the real output folder
        # (submissions AND the dashboard now live under output_dir).
        output_dir=demo / "Canvas Offline Dashboard",
        data_dir=demo,
        opener_port=8765,
        dialog_icon=str(real / "dialog_icon.png"),
        launch_prompt=True,
    )


def seed_state(config: Config):
    """Mark every PAST assignment (all courses) as already handled on prior days, so only the
    NEW assignment shows as 'new' / 'just came due'. Also wipes the demo course folders so each
    run downloads fresh (files show as new)."""
    for c in COURSES:
        shutil.rmtree(config.output_dir / sanitize(c["name"]), ignore_errors=True)
    (config.data_dir / "state.json").unlink(missing_ok=True)
    # Wipe the cached avatars so each demo reflects the current set of stock faces.
    shutil.rmtree(config.data_dir / "avatars", ignore_errors=True)
    st = State(config.state_path)
    for c in COURSES:
        for i in range(1, c["past"] + 1):
            aid = str(int(f"{c['id']}{i:02d}"))
            st.assignment(aid)["due_report_done"] = True
            st.assignment(aid)["due"] = _past_due(i)
            for idx, (u, _, _, _) in enumerate(STUDENTS):
                if idx == 9 and i in (3, 7):
                    continue
                # Same key shape discover.attempt_key builds: course:assignment:user:attempt.
                st.attempt(f"{c['id']}:{aid}:{u}:1")["downloaded"] = True
    st.save()


def run_demo():
    config = build_config()
    seed_state(config)
    if M.prompt_launch(config) == "run":
        M.run(config, open_dashboard=True, client=FakeClient())
    else:
        print("Demo: you clicked 'Not Now' (in a real morning, you'd run it later).")


if __name__ == "__main__":
    run_demo()
