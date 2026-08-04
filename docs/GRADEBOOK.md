# GRADEBOOK — in-dashboard scoring, CSV export, and optional posting to Canvas

**Goal:** let the instructor record a score for each student *while reviewing their submissions in
the dashboard*, save those scores locally, and then either export them as a Canvas-import CSV or
push them straight into Canvas.

> Read `README_TECHNICAL.md` and `docs/ARCHITECTURE.md` first for how the tool is put together.
> This brief assumes that context.

---

## 0. The safety model (read this first)

The Blackboard original of this tool forbade **all** writes to the LMS, because its access came
from an admin-approved, account-level integration — writing would have exceeded what IT signed
off on. Canvas changes that calculus: the tool authenticates with the instructor's **own personal
access token**, which carries exactly their own permissions. Posting a grade through it is the
same act as typing that grade into SpeedGrader.

So writing is permitted — but it is deliberately made **hard to do by accident**:

1. **The dashboard never writes to Canvas.** Typing a score in the browser posts to the local
   companion, which writes a local file. Nothing more. This is a hard rule: no JavaScript in a
   generated page may ever hold a Canvas token or call a Canvas endpoint.
2. **Posting is a separate, explicit command:** `python -m canvasdash --post-grades`.
3. **It is off by default.** It refuses to run unless `"allow_grade_posting": true` is set in the
   config. With that false — the shipped default — the tool issues only read-only GETs, and
   `docs/ARCHITECTURE.md §3` describes it accurately as read-only.
4. **It shows a diff and demands confirmation** before writing anything, and `--dry-run` stops
   after the diff.
5. **It refuses to clobber.** If a score changed in Canvas since the tool last posted it, someone
   edited it there; that cell is skipped and reported rather than overwritten (`--force` to
   override).

An instructor who wants nothing to do with writing simply leaves `allow_grade_posting` false and
uses the CSV export (§4), which is a complete path on its own.

---

## 1. Why this is tractable: reuse the "opener" companion

The dashboard is a static `file://` HTML page — it can't write files by itself. But the project
**already** has the exact mechanism needed: the **opener companion** (`canvasdash/opener.py`), a
token-protected local server on `127.0.0.1` that the dashboard calls. It already:

- `GET /open`  — open a file in its native app
- `GET /mail`  — open a pre-filled mailto draft
- `POST /avatar` — **receives data from the browser and writes a file** (a dropped photo)

**Saving a score is the same pattern as `/avatar`.** Add a `POST /grade` endpoint that accepts
`{course_id, assignment_id, user_id, score, (optional) comment}` (token-checked) and writes it to
a local **scores store**. The dashboard's JS posts to it exactly like the avatar-drop code does
(`canvasdash/dashboard.py` → `_avatar_script`, and `bbOpen`/group-mail scripts are the JS templates
to copy). No new server, no new dependency.

If `opener_port: 0` (companion disabled), the grading UI degrades gracefully — inputs still work
in-page and a **"Download CSV"** button lets the user save scores manually (see §4).

---

## 2. The scores store

Dashboards are regenerated every run (one timestamped snapshot per run,
`Dashboard/YYYY-MM-DD__HH-MM.html`), so **scores cannot live in the HTML**. They live in a
separate store, keyed by **identity, not by run**, so every snapshot sees the same scores:

- **Key:** `(course_id, assignment_id, user_id)` — stable Canvas ids the tool already has
  (`canvasdash/discover.py`: courses, assignments, roster).
- **Value:** `{ score, comment?, updated_at, posted_at?, posted_score? }`. The last two are
  written by `--post-grades` and are what make re-posting idempotent and drift detectable.
- **Format & location:** a single JSON file the companion read-modify-writes atomically (write
  temp + `os.replace`, like `state.py`/`opener.py` already do for `0600` files) at
  **`~/.canvasdash/grades.json`**. JSON handles single-cell updates cleanly, which CSV does not.
  CSV is the **export** only, generated on demand into `~/Canvas Offline Dashboard/Gradebook/`.

**Concurrency:** two processes touch the store — the **companion** writes on each `POST /grade`,
and the **morning run** reads it at dashboard-generation time to pre-fill inputs. Overlap is rare
(single user), but write atomically and re-read before write. `canvasdash/state.py` is the
existing JSON-persistence pattern to follow.

**Reload into new dashboards:** `canvasdash/main.py` `run()` loads the store and passes the scores
into `DashboardData` so `render()` pre-fills each input's `value=`. Entered scores reappear in
every future dashboard — that is what makes it feel like a persistent gradebook.

---

## 3. Where the grading UI goes

**The per-assignment roster page is the primary home**, with the same input mirrored on the detail
page. The roster page (`canvasdash/dashboard.py` `_render_assignment_page`, one row per student,
already showing status + file links) is where you're already looking at each student's work, so
add a **Score** input and an optional **comment** field per row, plus a **"Download CSV"** button
for that assignment. The per-student **detail page** gets the same input (same store) for when a
submission is opened up close. A dedicated course **gradebook grid** (students × assignments) is a
possible later phase, not phase 1.

The flow is: type a score → JS `POST /grade` to the companion → companion writes the store → a
small "saved ✓" affordance. Debounce/save-on-blur so it isn't chatty.

Validate against the assignment's `points_possible` (already fetched) and warn — don't block — on
a score above it, since extra credit is legitimate.

---

## 4. Export: the Canvas-import CSV

A **"Download CSV"** action produces a file the instructor uploads via **Canvas → Grades →
Import**. Canvas's import format is well documented and stable — unlike Blackboard's, which the
original version of this brief said had to be reverse-engineered from a real export:

```
Student,ID,SIS User ID,SIS Login ID,Section,Homework 11 (2157599)
    Points Possible,,,,,20
"Doe, Jane",987,,jdoe,PHYS 220,18
```

- The header for each assignment column is **`<Assignment Name> (<assignment_id>)`**. The id in
  parentheses is what makes Canvas match the column to an existing assignment instead of creating
  a new one — the single most important detail in the format.
- The second row is literally `    Points Possible` in the Student column, with each assignment's
  `points_possible` in its own column.
- `ID` is the Canvas user id. `SIS User ID` / `SIS Login ID` may be blank; Canvas matches on `ID`.

Two ways to emit it:

- The companion writes the CSV to `~/Canvas Offline Dashboard/Gradebook/<Course>.csv` on demand
  (reuse `canvasdash/gradesheet.py`, which already writes the per-course `submission_status.csv`
  matrix) and `/open`s it; **or**
- The page builds the CSV client-side from the current inputs and triggers a browser download
  (works even with the companion off).

---

## 5. Posting to Canvas (opt-in)

`python -m canvasdash --post-grades [COURSE]`

1. Refuse unless `allow_grade_posting: true`. Print how to enable it, and what enabling it means.
2. Fetch current Canvas scores for the affected assignments and print a diff:
   student, assignment, Canvas score → local score. **`--dry-run` stops here.**
3. Require an explicit typed confirmation (not a bare y/n).
4. Post **per assignment**, not per student:
   `POST /api/v1/courses/{cid}/assignments/{aid}/submissions/update_grades` with
   `grade_data[<user_id>][posted_grade]` and `grade_data[<user_id>][text_comment]`. This returns a
   **Progress** object; poll `/api/v1/progress/{id}` until `workflow_state` is
   `completed`/`failed`. One request per assignment keeps this well inside Canvas's rate limits.
5. Record `posted_at` + `posted_score` per cell, so a second run reports "0 changed" rather than
   re-posting.
6. **Drift guard:** if Canvas's current score differs from the `posted_score` we last wrote,
   someone edited it in Canvas — skip and report, unless `--force`.
7. Refuse (with a clear message) where posting would be wrong or would fail: anonymous or
   moderated grading, and submissions marked excused.

---

## 6. Suggested phased plan

1. **Store + companion write path.** New `canvasdash/grades.py` (load/save/merge, atomic). Add
   `POST /grade` to `canvasdash/opener.py` (token-checked, validated). Unit-test the store and the
   endpoint with a fake request (mirror `tests/` style — stdlib `unittest`, no new deps).
2. **Reload into the dashboard.** `main.py` loads scores → `DashboardData`; `render()` pre-fills
   input values on the roster page. Verify a score survives a re-render (a new snapshot shows it).
3. **UI + save-on-blur JS.** Add the input(s) + a JS `postGrade()` (copy the avatar-drop fetch),
   with a "saved ✓" affordance and graceful degrade when `opener_port: 0`.
4. **CSV export.** "Download CSV" per course/assignment, in the §4 format. Validate by importing
   into a Canvas sandbox course.
5. **Posting.** `--post-grades` per §5, `--dry-run` first, tested against a sandbox course.
6. **Docs + tests.** Update `README_TECHNICAL.md` (feature + config), `docs/ARCHITECTURE.md` §3a/§4
   (the write path and the local grades file; FERPA note), and the demo. Add regression tests.

---

## 7. Code map (files this will touch)

| File | Role in this feature |
|---|---|
| `canvasdash/opener.py` | Add `POST /grade`; the local write path (model on `do_POST` `/avatar`) |
| `canvasdash/grades.py` *(new)* | Load/save/merge the scores store atomically; build the CSV; post to Canvas |
| `canvasdash/dashboard.py` | Grading inputs on the roster page; `postGrade()` JS; pre-fill values |
| `canvasdash/main.py` | Load scores into `DashboardData` before `render()`; wire `--post-grades` |
| `canvasdash/config.py` | `allow_grade_posting`, `grades_path`, `gradebook_dir` (already added) |
| `canvasdash/gradesheet.py` | Reuse for CSV writing conventions |
| `tests/` | New tests for the store, the endpoint, CSV shape, and posting idempotency |

**Guardrails:** token-protect `/grade`; validate inputs (numeric, bounded); write `0600`; treat
the scores file as FERPA data (local only, gitignored); **never let a generated HTML page hold a
Canvas token or call a Canvas endpoint**; keep posting behind `allow_grade_posting` + explicit
confirmation.
