# Offline Interactive Dashboard & Downloader for Canvas

A local tool **for faculty** that downloads the student submissions from your Canvas courses and
builds an interactive HTML dashboard each morning: who submitted, who's late, who's missing —
with the actual files (code, notebooks, plots) pulled down for offline grading. It uses the
official Canvas LMS REST API with your own access token. No browser automation, no scraping, no
vendor cloud, no data leaving your machine.

*Not affiliated with, or endorsed by, Instructure. "Canvas" is a trademark of its respective
owner; it's used here only to describe what this tool works with.*

> **You'll need Python.** This is a Python program, so **Python 3 must be installed** to run it.
> On **macOS**, Python 3 is already there (it ships with the system / Xcode Command Line Tools) —
> nothing extra to install. On **Windows**, Python is a *separate* download from
> [python.org](https://www.python.org/downloads/).
>
> **Operating system: macOS and Windows.** Built and tested on both. Every
> operating‑system‑specific command lives in a single file — `canvasdash/osutil.py` — which now
> has working macOS and Windows branches (dialog, file‑opening, mail). Scheduling lives outside
> Python: `launchd` on macOS (`install/launchagents/`), Windows Task Scheduler on Windows
> (`install/windows/`). Linux is best‑effort (files/URLs via `xdg-open`, a tkinter dialog) but
> not regularly tested.

## Your own token, no IT ticket

There is no shared account and nothing for an administrator to approve. Each instructor:

1. Generates their own Canvas **access token** — Account → Settings → "+ New Access Token".
   Takes about a minute; see **`docs/SETUP.md`**.
2. Runs the tool locally with that token.

The token carries **exactly your own Canvas permissions** — it can only reach the courses you
teach, and it can't do anything you couldn't do by hand in Canvas. Read **`docs/SETUP.md` first.**

---

## Setting up with an AI assistant

Not comfortable with a terminal? You can paste this README (and `docs/SETUP.md`) into an AI
assistant such as ChatGPT or Claude and ask it to walk you through the setup step by step. It can
help you install Python, create the virtual environment, run the guided `install/setup_config.py`,
edit your config, and — most usefully — explain any error you hit (e.g. "what does HTTP 401 mean?").
If you point a coding‑capable assistant at the downloaded folder, it will also read `AGENTS.md`,
which is written for exactly this purpose.

**One step only _you_ can do — no AI can do it for you:**

**Generate your Canvas access token** in Canvas: Account → Settings → Approved Integrations →
"+ New Access Token" (`docs/SETUP.md`). Canvas shows it once, so copy it right away.

> **Safety:** never paste your access **token** into a public AI chat — it's a password that
> grants your full Canvas access. Share the *steps* and *error messages*, not the token itself.

---

## Getting started

You run the tool from its Python source — that's the whole program. (On macOS you can
optionally wrap it in a one‑click Dock app, described further down; that app is just a launcher
for this same code.)

Four steps, about ten minutes: **get the code → generate your token → set up your config →
run it.** Steps 5 and 6 are optional extras you can add later.

### 1. Get the code and install dependencies

**macOS / Linux:**

```bash
git clone https://github.com/zimmermant/canvas-offline-interactive-dashboard.git
cd canvas-offline-interactive-dashboard

# Option 1: a virtual environment (recommended)
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

# Option 2: Anaconda
# conda create -n canvasdash python=3.11 && conda activate canvasdash
# pip install -r requirements.txt
```

**Windows (PowerShell):**

```powershell
git clone https://github.com/zimmermant/canvas-offline-interactive-dashboard.git
cd canvas-offline-interactive-dashboard
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

(No `git`? Use the green **Code → Download ZIP** button on GitHub and unzip it instead. The only
dependency is `requests`. On Windows, Python is a separate install from
[python.org](https://www.python.org/downloads/).)

> **Apple Silicon note:** build the venv from a *native arm64* Python (e.g. `/usr/bin/python3`)
> so it doesn't run under Rosetta. See `README_TECHNICAL.md` if macOS warns about Intel apps.

**Every `python3`/`python` command below the rest of this guide runs against that virtual
environment**, not your system Python — the system one doesn't have `requests` installed and
will fail with `ModuleNotFoundError: No module named 'requests'`. Either **activate the venv
once per terminal session**:

```bash
source .venv/bin/activate                 # macOS/Linux — then `python3` below means the venv
```
```powershell
.\.venv\Scripts\Activate.ps1              # Windows — then `python` below means the venv
```

**or** skip activation and call the venv's interpreter directly by its full path every time
(`.venv/bin/python …` on macOS/Linux, `.venv\Scripts\python.exe …` on Windows) — that's what the
commands in this README fall back to whenever they're run non‑interactively (e.g. `install.ps1`).

**Want to see it work before setting anything up?** Run the demo — fake students, fake courses,
no credentials, never contacts Canvas:

```bash
python3 demo/demo_run.py          # venv activated
.venv/bin/python demo/demo_run.py # venv not activated
```

### 2. Generate your Canvas access token

In Canvas: **Account → Settings → Approved Integrations → "+ New Access Token"**.

- **Purpose:** anything you like, e.g. `Offline submission dashboard`.
- **Expires:** leave blank for a token that doesn't expire. If your institution requires a date,
  pick one past the end of term — the tool starts failing with HTTP 401 the moment it lapses.

**Copy the token immediately.** Canvas shows it exactly once. If you lose it, delete that token
and generate a new one. Full walkthrough, including how to find your Base URL: **`docs/SETUP.md`**.

### 3. Enter your credentials (one time)

```bash
python3 install/setup_config.py                 # macOS/Linux (add --interactive to type instead)
```
```powershell
python install\setup_config.py                  # Windows (add --interactive to type instead)
```

This **creates `~/.canvasdash/config.json` and opens it in your editor** so you can paste in
your `access_token` and save (the `domain` is pre‑filled — edit it if your institution differs).
Add `--interactive` to type the values at a prompt instead, with the token masked.

**Finding your `domain`:** log into Canvas — the Canvas dashboard or any one of your courses both
work — and look at your browser's address bar. Take the `https://` and everything up to (but not
including) the next `/`, e.g. `https://canvas.yourschool.edu/courses/12345` → `domain` is
`canvas.yourschool.edu`.

**Set `term_filter` to `[]` (empty) for now.** The template pre‑fills it with a placeholder
semester name (`"Fall 2026"`) that almost certainly won't match yours — left as-is, it silently
filters out every course you teach. Canvas doesn't standardize how semesters are named, so run
with it blank first; step 4 below shows you the exact term‑name strings your institution uses,
and you fill one in then.

**`course_filter` (optional) — for watching specific courses instead of a whole term.** Leave it
`[]` and run `--check` (step 4); it prints one line per course like `PHYS-220-01: Physics I
[term: Fall 2026]`. Put the part before the colon into `course_filter`, e.g.
`"course_filter": ["PHYS-220-01", "PHYS-401-01"]` — or the numeric Canvas id shown instead, for a
course with no code. If you set both `term_filter` and `course_filter`, a course must match
*both* to be watched; most people only need `term_filter`.

The file is written `chmod 600` (readable only by you). Re‑running never overwrites an existing
config — it just reopens it for editing. See `docs/CONFIGURATION.md` for every available field.

### 4. Verify, then run

```bash
python3 -m canvasdash --check    # macOS/Linux: authenticate + list your courses, download nothing
python3 -m canvasdash            # full run: download + build dashboard + open it
```
```powershell
python -m canvasdash --check     # Windows (or: .\install\run.ps1 --check)
python -m canvasdash             # Windows (or: .\install\run.ps1)
```

`--check` prints **whose** token is configured and lists the courses you teach with their exact
term names — copy one of those strings into `term_filter` in your config to watch just that
semester. It downloads nothing, so it's safe to run as often as you like.

Submissions land in `~/Canvas Offline Dashboard/<Course>/<Assignment>/`, and the dashboard opens
from `~/Canvas Offline Dashboard/Dashboard/`.

Useful flags:

```bash
python3 -m canvasdash --dry-run   # analyze + build dashboard, download nothing, save no state
python3 -m canvasdash --no-open   # don't auto-open the dashboard
python3 -m canvasdash --no-prompt # skip the "Run now / Not now" dialog
python3 -m canvasdash --gradebook # shortcuts page: Grades + Modules buttons for each course
```

### 5. (Optional) clickable file links in the dashboard

The dashboard's filenames can open straight in their native app (VS Code, Preview, …) instead of
as plain `file://` links, via a tiny localhost‑only helper. Start it in a spare terminal:

```bash
./install/run_opener.sh          # macOS/Linux
```
```powershell
.\install\run_opener.ps1         # Windows
```

Leave it running while you use the dashboard. To have it start automatically at login, install
the launchd agent (macOS) or Task Scheduler task (Windows) described further down.

It binds to `127.0.0.1` only, is token‑protected, and can open files only under your download
folder (see `docs/ARCHITECTURE.md`). Skip it entirely by setting `"opener_port": 0` in your
config; the dashboard still works, with plain `file://` links.

### 6. (Optional) grade while you review

Each per‑assignment page has a **Score** box beside every student's files. Scores save locally to
`~/.canvasdash/grades.json` and reappear in every later dashboard. Get them into Canvas either
with the **Download CSV** button (upload at Canvas → Grades → Import) or, if you opt in with
`"allow_grade_posting": true`, by pushing them directly:

```bash
python3 -m canvasdash --post-grades --dry-run   # show exactly what would change, write nothing
python3 -m canvasdash --post-grades             # ...then do it, after a typed confirmation
```

Posting is **off by default** — with `allow_grade_posting` unset the tool only ever reads from
Canvas. Details and safeguards: **`docs/GRADEBOOK.md`**.

---

## Optional: one‑click launch (macOS Dock app)

If you'd rather click an icon than use the terminal, you can wrap the tool in a small macOS app.
This is a convenience, not a separate product — it just runs the same `python3 -m canvasdash`.

### Build the app once

Run this **one** command, substituting your Python path and project path:

```bash
osacompile -o ~/Applications/"Canvas Offline Dashboard.app" \
  -e 'do shell script "cd /path/to/canvas-offline-interactive-dashboard && /path/to/python3 -m canvasdash --no-prompt"'
```

- Find your Python path with `which python3` (or your conda env's python).
- To use a custom icon, drop a `.png`/`.icns` onto the app's Get‑Info icon, or replace
  `Contents/Resources/applet.icns` inside the app bundle.

### Launch it

1. **First launch only:** macOS Gatekeeper will warn that the app is from an unidentified
   developer (it's unsigned). **Right‑click the app → Open → Open.** You only do this once. (If
   your institution locks this down, IT can approve it; the app contains no third‑party code —
   it just runs the Python you already reviewed.)
2. It runs a download + builds the dashboard, then opens the dashboard in your browser. There is no
   pop‑up to click through in this version — clicking the app *is* "run now."

### One‑time setup still applies

The app uses the same `~/.canvasdash/config.json`. Run `python3 install/setup_config.py` once before the
first launch (step 3 in **Getting started**). After that, the app just works on double‑click.

### (Optional) run automatically every morning

You can install a per‑user `launchd` agent that runs the tool at login and at a set time each
morning (it wakes and runs even if the Mac was asleep). See the tool's operator notes / the
included `install/launchagents/com.fmu.canvasdash.plist` (edit the project path, then `launchctl bootstrap`). It runs as
you, with your credentials, read‑only. Remove it anytime with `launchctl bootout`.

---

## Optional: one‑click launch (Windows Start Menu)

The Windows equivalent of the macOS Dock app — a Start Menu shortcut that runs the dashboard with
no terminal. From the project root:

```powershell
powershell -ExecutionPolicy Bypass -File install\windows\install_shortcut.ps1
```

This adds **"Canvas Offline Dashboard"** to your Start Menu (press Start and type it). Clicking it
shows the "Download from Canvas?" dialog, then downloads + builds + opens the dashboard — using the project
virtualenv's windowless `pythonw.exe`, so no console window appears. It's branded with the
project icon. Options: `-NoPrompt` (run immediately, no dialog), `-Name "…"` (custom label),
`-Remove` (delete it). Per‑user, no admin rights required. One‑time setup (credentials) still
applies first.

## Optional: run automatically every morning (Windows)

On Windows, the same automation is done with **Task Scheduler**. From the project root in
PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File install\windows\install_tasks.ps1
```

This registers two per‑user tasks (no admin rights needed): a **morning dashboard** that runs at
logon and daily at a set time — waking the PC and running the missed job if it was off/asleep —
and the **opener companion**. Options: `-Time 07:30`, `-NoPrompt`, `-SkipOpener`. Remove
everything with `install\windows\uninstall_tasks.ps1`. Full details, including how to run it by
hand with `install\run.ps1`, are in **`install/windows/README.md`**.

---

## Troubleshooting

| Symptom | Most likely cause | Fix |
|---|---|---|
| **HTTP 401 Unauthorized** (on `--check` or run) | The access token is mistyped, was truncated on paste, expired, or was deleted in Canvas. | In Canvas, Account → Settings → "+ New Access Token", then re‑run `install/setup_config.py` and paste the new one. |
| **HTTP 403 Forbidden** (on a specific course) | You aren't an active **Teacher** in that course. | Confirm your enrollment in Canvas. Use `course_filter` or `term_filter` to skip courses you don't teach. (A 403 that says *"Rate Limit Exceeded"* is different — that's Canvas throttling a big run, and the tool retries it automatically.) |
| **"0 courses found"** | `term_filter` / `course_filter` is excluding everything, or the courses aren't published. | Run `--check`: it prints your courses with their exact term names. Copy one of those strings into `term_filter`, or set both filters to `[]` to watch everything. |
| **Port binding error / "address already in use"** | Something else is using the companion's local port (`8765`). | Change `opener_port` in `~/.canvasdash/config.json` to a free port (e.g. `8770`), or set it to `0` to disable the companion. |
| **Gatekeeper: "cannot be opened…unidentified developer"** (Dock app) | The app is unsigned. | **Right‑click → Open → Open** (first launch only). Or have IT allow it — the app is just a launcher for the source you can review. |
| **`ModuleNotFoundError: requests`** (running from source) | Dependencies not installed, or wrong Python. | `pip install -r requirements.txt` into the same interpreter you run with (mind venv/conda activation). |
| **Dashboard opens but photos/file links don't work** | The optional companion isn't running, or its port changed. | Install/restart the "opener" companion, or ignore — the dashboard still works with plain links. |

If `--check` fails, run it again and read the printed error — it names the failing step (auth vs
course discovery).

---

## What's in this repository

| Path | Purpose |
|---|---|
| `README.md` | This file — install, run, troubleshoot |
| `README_TECHNICAL.md` | Deeper operator/developer notes (companion, scheduling, internals) |
| `AGENTS.md` | Orientation for an AI assistant helping you set up (auto-read by coding assistants) |
| `docs/` | `SETUP.md`, `ARCHITECTURE.md`, `CONFIGURATION.md`, `DESIGN_NOTES.md`, `GRADEBOOK.md` |
| `install/` | `setup_config.py` (guided credential setup), the run scripts, the macOS launch agents (`launchagents/`), and the Windows Task Scheduler setup (`windows/`) |
| `demo/` | A self‑contained, fake‑data demo you can run to show colleagues |
| `canvasdash/` | The program's source code — **you don't need to open this** |
| `config.example.json` | Template for your `~/.canvasdash/config.json` |

## Data & privacy (please read)

Downloaded submissions and generated dashboards are **FERPA‑protected student records**. They live
only on your machine (`~/Canvas Offline Dashboard/` and `~/.canvasdash/`). Keep dashboard files to yourself,
don't sync them to shared/cloud folders, and delete them when you no longer need them. Student
photos can be turned off with `"student_photos": false`. See `docs/ARCHITECTURE.md §4` for the full
data lifecycle and how to purge everything.

## Possible future versions

The current release runs from the Python source (with the optional one‑click Dock app above).
The following are **ideas for future versions, not part of this release**:

- **A pre‑built, code‑signed download** (macOS `.app` / Windows `.exe`) so faculty could install
  without a terminal at all. The tradeoff is the cost of code signing and the Gatekeeper /
  Windows‑SmartScreen friction of distributing an unsigned or newly‑signed binary.
- **Support for admin‑issued Developer Keys** (Canvas's authorization‑code OAuth flow, with
  refresh tokens), for institutions that disable self‑service access tokens. The seam for this
  is already isolated in `canvasdash/auth.py`.

Design notes and rationale for these live in `docs/DESIGN_NOTES.md`.

## Support & license

This is faculty‑to‑faculty software provided as‑is, with no warranty. You are responsible for
your own API credentials and for your institution's approval and data‑handling policies. It is
released under the **MIT License** (see the [LICENSE](LICENSE) file at the project root) — you are free to
use, modify, and redistribute it, keeping the copyright and license notice intact.
