# AGENTS.md — orientation for AI coding assistants

You are (most likely) helping a **faculty member set up and run this tool** on their own machine.
Read this file first, then `README.md` and `docs/SETUP.md`. Be patient and concrete: assume the
user is not a programmer.

## What this is

A local Python tool (package `canvasdash`) that uses a faculty member's *own* Canvas access
token to download their students' submissions and build a daily HTML "morning dashboard" (who
submitted / late / missing). All data stays on the user's machine — no third-party cloud.
**Platform: macOS and Windows** (both tested; all OS-specific code is isolated in
`canvasdash/osutil.py`). Linux is best-effort (`xdg-open` + a tkinter dialog) but not regularly
tested.

It is **read-only to Canvas by default.** The one optional write path (posting grades) is off
unless the user sets `allow_grade_posting: true` *and* runs `--post-grades` explicitly — see
the guardrails below.

## The one step you (the AI) cannot do — the human must do it

Do **not** fabricate a token, invent a fake one, or claim you performed this. Walk the user
through it and then continue:

**Generate a Canvas personal access token.** In Canvas: **Account → Settings → Approved
Integrations → "+ New Access Token"**. Leave "Expires" blank if allowed. Canvas shows the token
**once** — they must copy it immediately. If they lose it, they delete that token and make a new
one.

There is **no campus IT approval step** and no developer-portal registration. (The Blackboard
predecessor of this tool required both; if a user expects that, reassure them it's gone.) If
their institution has disabled manual token generation, the "+ New Access Token" button is
absent — that needs a Developer Key from their Canvas admin, which is a code change in
`canvasdash/auth.py`, not a config change.

## Setup you CAN help with (in order)

1. Confirm Python 3 exists: `python3 --version` (macOS/Linux) or `python --version` (Windows).
   macOS has it preinstalled; on Windows it's a separate install from python.org.
2. Create a virtual environment and install the one dependency:
   - macOS/Linux: `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
   - Windows (PowerShell): `python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -r requirements.txt`
   On **Apple Silicon**, build the venv from a *native arm64* Python (e.g. `/usr/bin/python3`) so
   it doesn't run under Rosetta — see `README_TECHNICAL.md`.
3. Run credential setup: `python3 install/setup_config.py` (Windows: `python install\setup_config.py`).
   By default it **creates `~/.canvasdash/config.json` from a template and opens it in the editor**
   for the user to paste in their **access token** (the **Base URL** is pre-filled). Add
   `--interactive` to type each value at a prompt instead (masked token). Re-running never
   overwrites an existing config — it just reopens it. On macOS/Linux the file is written `600`;
   on Windows it lives in the private user profile.
4. Verify (downloads nothing): `.venv/bin/python -m canvasdash --check` (Windows:
   `.venv\Scripts\python.exe -m canvasdash --check`, or `.\install\run.ps1 --check`) — prints who
   the token belongs to and lists the courses with their term names.
5. Full run: `.venv/bin/python -m canvasdash` (Windows: `.\install\run.ps1`).

To try the tool with **no credentials and no real data**, run the demo: `python3 demo/demo_run.py`
(fake students, never contacts Canvas).

## Common errors → what they mean

| Symptom | Meaning / fix |
|---|---|
| **HTTP 401** | The access token is mistyped, was truncated on paste, expired, or was deleted in Canvas. Generate a fresh one and re-run `setup_config.py`. |
| **HTTP 403** on a course | The user isn't an active teacher in that course, or Canvas withholds a field from their role. Note: a 403 whose *body* says "Rate Limit Exceeded" is throttling, not permissions — the client already distinguishes the two. |
| **"0 courses found"** | `term_filter`/`course_filter` is excluding everything, or the courses are unpublished. Run `--check` and compare the printed term names against the config. |
| **`ModuleNotFoundError: requests`** | Dependencies not installed in the interpreter being used (activate the venv). |
| **Port already in use** | Change `opener_port` in the config (or set it to `0` to disable the optional companion). |
| **"Support Ending for Intel-based Apps" (macOS)** | The venv was built from an Intel Python; rebuild it from a native arm64 Python (see `README_TECHNICAL.md`). |

## Safety guardrails (important)

- The **access token is a password** — it grants the user's full Canvas access. Never print it,
  commit it, log it, or paste it into a public chat. On macOS/Linux `~/.canvasdash/config.json`
  must stay `chmod 600`; on Windows it lives in the user's private profile
  (`%USERPROFILE%\.canvasdash\`) and POSIX perms don't apply.
- Downloaded submissions, generated dashboards, entered grades, and student photos are
  **FERPA-protected student records.** Never upload, commit, or sync them. They live in
  `~/Canvas Offline Dashboard/` and `~/.canvasdash/` (outside this repo; also gitignored).
- **Don't add write calls to Canvas.** The only sanctioned write is grade posting via
  `--post-grades`, which is gated on `allow_grade_posting` and requires typed confirmation.
  Nothing in the dashboard or the opener companion may call a Canvas write endpoint — typing a
  score in the dashboard writes to a *local* file only.
- Don't commit anything ignored by `.gitignore` (config, dashboards, avatars, grades, the `.venv`).

## Where things are

| Path | What |
|---|---|
| `canvasdash/` | The source. OS-specific code is isolated in `canvasdash/osutil.py`; all Canvas API knowledge is in `api.py`, `auth.py`, `discover.py`, and `download.py`. |
| `install/` | `setup_config.py`, the run scripts (`run.sh`/`run.ps1`), macOS launch agents (`launchagents/`), and Windows Task Scheduler setup (`windows/`). |
| `docs/` | `SETUP.md`, `ARCHITECTURE.md`, `CONFIGURATION.md`, `DESIGN_NOTES.md`, `GRADEBOOK.md`. |
| `demo/` | Self-contained fake-data demo (`demo_run.py`). |
| `tests/` | stdlib `unittest`, no pytest. Run with `.venv/bin/python -m unittest discover -s tests`. |
| `config.example.json` | Template for `~/.canvasdash/config.json`. A test asserts it stays in sync with the `Config` dataclass — change both together. |
