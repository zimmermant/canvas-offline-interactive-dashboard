# Canvas Offline Dashboard — Design Notes

*(The product decisions below carry over unchanged from the tool's Blackboard original — they
describe cadence and behavior, not any one LMS. The API facts have been replaced with Canvas's.
For the authoritative current picture see `README_TECHNICAL.md` and `docs/ARCHITECTURE.md`.)*

A daily, automated tool that downloads new Canvas assignment submissions for all of an
instructor's courses and produces a morning summary dashboard.

---

## What it does

Every morning at login, the tool:

1. Scans **all** the instructor's courses for assignments that recently came due.
2. Downloads any **new** submission files (and text/URL submissions).
3. Files everything into `Course / Assignment / LastName_FirstName_...`.
4. Produces an **auto-opening dashboard** summarizing the night's activity.

---

## Confirmed requirements (decisions log)

| Decision | Choice |
|---|---|
| Scope | **All assignments**, all courses, automatically |
| Trigger | **Auto-run at login** every morning (macOS launchd LaunchAgent; Windows Task Scheduler) |
| Text/online-text submissions | **Save them** (as `.txt`, with the HTML flattened to readable prose) |
| URL submissions | Save the submitted link as `_submitted_url.txt` |
| Python code submissions (`.py`/`.pyw` + `.ipynb` notebooks) | Keep the original **and** write a `_nocomments` copy with all `#` comments stripped (via `tokenize`, so `#` inside strings is safe) and docstrings removed (via AST; `strip_docstrings`, default on; sole-statement docstrings replaced with `pass`). **Shebang lines kept.** For notebooks, only Python code cells are stripped; markdown + cell-magic cells untouched |
| Status spreadsheet | Each run writes/overwrites a per-course `submission_status.csv`: columns = Last Name, First Name, then one per assignment; cell = blank (on time), `L` (late), `X` (missing, past due); blank if not yet due. Also shown inline in the dashboard as a grid with big red ✕'s |
| Student identifier | Dashboard shows the student's **email** after their name (from the Canvas roster's `email`, falling back to `<login_id>@<student_email_domain>`); filenames use the login id |
| Open-file companion | A localhost-only server (token-protected, restricted to `output_dir`) lets dashboard filename links open files in their native app. Disable with `opener_port: 0` |
| Re-run behavior | **Skip unchanged files** (SHA-256 hash check); if a file changed, **keep both versions** |
| Directory structure | `Canvas Offline Dashboard / <Course> / <Assignment> / <files>` |
| File naming | Start with **LastName_FirstName_** then login id + original filename |
| Delivery | **Auto-opening dashboard file** (stays local; no student data transmitted) |
| Late submissions | **Always watched, indefinitely**; each late arrival reported **once**, the morning after it lands |
| Missing — freshly due | Reported in the dashboard when the assignment comes due |
| Missing — older assignments | Re-surfaced **once per week** (weekly outstanding-work roundup), never daily |
| Writing to the LMS | **Read-only by default.** The one opt-in write path is grade posting; see `docs/GRADEBOOK.md` |

---

## Reporting cadence

- **Daily dashboard:** new on-time submissions, newly-arrived late submissions (any age of
  assignment), and missing students for assignments that just came due.
- **Weekly roundup:** outstanding (still-missing) submissions for older assignments.
- A **state file** ensures every event is reported exactly once; missing-work re-surfaces
  only on the weekly cadence.

---

## Directory & naming example

```
Canvas Offline Dashboard/
├── PHYS 301 - General Physics/
│   ├── Homework 3/
│   │   ├── Engelhardt_Larry_lengelhardt_lab3.pdf
│   │   └── Smith_John_jsmith_lab3.pdf
│   └── Midterm/
└── PHYS 205 - Modern Physics/
```

**Resubmissions:** Canvas keeps **one submission object per (assignment, student)** and appends
each resubmission to its `submission_history`, incrementing `attempt`. So the tool's state key
includes the attempt number (`<course>:<assignment>:<user>:<attempt>`) — without it a
resubmission would reuse the previous attempt's record and never be reported as new. A SHA-256
hash per file is the backstop: an identical file is skipped, a changed one is saved alongside
with a date suffix.

---

## Architecture

| Module | Responsibility |
|---|---|
| `config.py` | Load domain + access token from a local 0600 config file or env vars |
| `auth.py` | Supply the Bearer token. Trivial for a personal access token; the seam for a Developer Key OAuth flow |
| `api.py` | GET wrapper: Bearer header (scoped to the Canvas host), `Link`-header pagination, retry/backoff on throttling and 5xx |
| `discover.py` | Courses, assignments, rosters, and the bulk submissions fetch; late/submitted predicates |
| `download.py` | Download new files only (hash-checked) into the Course/Assignment tree; save text and URL submissions |
| `codeproc.py` | For `.py`/`.pyw`/`.ipynb` submissions, write a comment-stripped `_nocomments` copy alongside the original |
| `gradesheet.py` | Write the per-course `submission_status.csv` matrix (on time / late / missing) |
| `opener.py` | Localhost "open file in native app" companion (token-protected, `output_dir`-scoped) |
| `gradebook.py` | Deep links into Canvas (Grades, Modules, SpeedGrader) + the Course Shortcuts page |
| `dashboard.py` | Generate the auto-opening morning dashboard (HTML) and its detail/assignment pages |
| `state.py` | Persist seen attempts, reported events, file hashes, weekly-roundup timestamp |
| `main.py` | Orchestrates a single morning run |

---

## Verified against official docs

REST endpoints (all `GET`; see `docs/ARCHITECTURE.md §3` for the full table with purposes):

| Purpose | Endpoint |
|---|---|
| Who am I | `/api/v1/users/self` |
| List my courses | `/api/v1/courses?enrollment_type=teacher&enrollment_state=active&include[]=term` |
| List assignments (with due dates) | `/api/v1/courses/{id}/assignments?include[]=all_dates` |
| List enrolled students | `/api/v1/courses/{id}/users?enrollment_type[]=student&include[]=email,avatar_url` |
| **All** submissions for a course | `/api/v1/courses/{id}/students/submissions?student_ids[]=all&include[]=submission_history` |
| Download a file | the attachment's own `url` (absolute; redirects to Canvas file storage) |

Canvas API facts this design depends on:

- **Pagination** is RFC 5988 `Link` headers, not a body envelope. Each page is a bare JSON array;
  follow `rel="next"` until absent. `per_page` maxes out at 100.
- **One bulk endpoint per course** replaces per-assignment polling. `students/submissions` with
  `student_ids[]=all` returns every student × every assignment in one paginated call — far fewer
  requests, which matters because Canvas throttles.
- **`late` and `missing` are booleans on the submission.** Canvas computes them itself, honoring
  per-section/per-student due-date overrides and late policies, so its flags beat our arithmetic.
  The due-date comparison remains a fallback for a submission that lacks them.
- **Canvas returns a placeholder submission for every enrolled student**, submitted or not. The
  test for a real submission is a non-null `submitted_at`, not the existence of the record.
- **`submission_history`** holds the individual attempts, each with its own `attempt`,
  `submitted_at`, `attachments`, and `body`.
- **`display_name` on an attachment is the student's real filename** and can be trusted — no
  storage-key indirection. `Content-Disposition` is only a fallback.
- **Attachment URLs are absolute and pre-signed**, redirecting off the Canvas host. The Bearer
  token is deliberately **not** sent to those hosts, which reject an unexpected `Authorization`
  header.
- **Throttling is a `403` whose body contains "Rate Limit Exceeded"**, plus `429`. A bare 403 is a
  permission error and must not be retried. `X-Rate-Limit-Remaining` warns before the quota runs
  out; Canvas penalizes parallel requests, so the client stays serial.
- **`login_id` requires permission.** When Canvas withholds it the tool falls back to
  `sis_user_id`, then the numeric id, so a filename prefix always identifies someone.
- **Every course contains a "Test Student"** (Student View). It is excluded from rosters, or it
  would appear as permanently missing in every assignment.

Sources: Canvas LMS REST API documentation (Courses, Assignments, Submissions, Users, Files),
`file.pagination.html`, `file.throttling.html`, and `file.oauth.html`.
