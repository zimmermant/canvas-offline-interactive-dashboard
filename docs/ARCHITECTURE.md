# ARCHITECTURE & SECURITY — for institutional review

**Audience:** university information‑security and Canvas administration staff evaluating this
tool for use by a faculty member.

**One‑sentence summary:** a local desktop tool that uses an instructor's own Canvas access token
to download that instructor's course submissions to their own encrypted disk and render a local
HTML dashboard — read‑only by default, with no third‑party services and no inbound network
exposure.

**Nothing here requires administrator action.** The instructor generates their own personal
access token in Canvas (Account → Settings → "+ New Access Token"), which carries exactly their
own permissions and no more. There is no developer key to issue, no account‑level entitlement to
grant, and no application ID to approve.

---

## 1. Trust boundaries & network topology

There are exactly **two** network peers.

```
   ┌─────────────────────────────────────────────────────────────┐
   │  Instructor's machine (macOS, single user account)          │
   │                                                             │
   │   canvasdash (Python)                                         │
   │      │  outbound HTTPS (TLS 1.2+), read‑only GETs           │
   │      ▼                                                      │
   │   ── internet ──►  {{BASE_URL}}  (your Canvas server)      │   ◄── peer #1
   │                                                             │
   │   local "opener" companion                                 │
   │      binds 127.0.0.1:8765  (loopback ONLY)                 │   ◄── peer #2 (localhost)
   │      ▲                                                      │
   │      │  the local HTML dashboard calls it to open files       │
   │   default browser (viewing a local file:// dashboard)         │
   └─────────────────────────────────────────────────────────────┘
```

- **Outbound (peer #1):** direct HTTPS to the institution's own Canvas REST API — plus, when a
  submission attachment redirects there, the institution's own Canvas file storage (for Canvas
  Cloud, Instructure's `*.instructure.com` / `*.inscloudgate.net` hosts serving pre‑signed
  download URLs). No proxy, no intermediary, no third‑party cloud, no analytics/telemetry
  endpoint. The bearer token is scoped to the Canvas host and deliberately withheld from those
  redirect targets.
- **Inbound (peer #2):** the optional "opener" companion is a small HTTP listener bound
  **strictly to `127.0.0.1`** (the loopback interface). It is **not** bound to `0.0.0.0` and is
  therefore unreachable from any other device on the campus network — it does not accept LAN or
  remote connections. It is additionally protected by a random per‑machine bearer **token**
  (stored `chmod 600`), and it only ever performs two local actions: (a) open a file that lives
  under the instructor's download folder in its native macOS application, and (b) open a
  pre‑filled `mailto:` draft. It cannot read, write, or serve arbitrary files, and it makes no
  outbound network calls.

> If loopback‑only inbound is still a concern, the companion is optional: set `opener_port: 0`
> and the tool runs with zero listening sockets (dashboard file links degrade to plain `file://`
> links). Nothing else changes.

## 2. Authentication

- **Credential:** a **personal access token** that the instructor generates for themselves in
  Canvas (Account → Settings → Approved Integrations → "+ New Access Token"). It is sent as
  `Authorization: Bearer <token>` on each request.
- **Scope:** the token inherits the instructor's own Canvas permissions. It cannot read a course
  they do not teach, and it cannot do anything they could not do by hand in the web UI. There is
  **no account‑level entitlement and no admin‑issued developer key**, so the tool's access is
  bounded by Canvas itself rather than by a promise made in software.
- **No interactive login, no redirect URI, no browser‑based consent, no refresh token.** A
  manually generated token does not expire unless the instructor sets an expiry, which is what
  makes unattended morning runs possible.
- **Credential storage:** the token and Base URL live in `~/.canvasdash/config.json`, created
  with `0600` permissions (owner read/write only). The token is never logged and is transmitted
  only to the institution's own Canvas host.
- **Revocation:** the instructor can delete the token in Canvas at any time; it stops working
  immediately. An administrator can revoke it from the user's account page.

## 3. Complete list of REST endpoints used

| Method | Endpoint | Purpose |
|---|---|---|
| `GET` | `/api/v1/users/self` | Confirm which account the token belongs to (shown by `--check`) |
| `GET` | `/api/v1/courses?enrollment_type=teacher&include[]=term` | List the courses this instructor teaches, with term names |
| `GET` | `/api/v1/courses/{id}/users?enrollment_type[]=student` | Course roster (name, email, avatar URL) |
| `GET` | `/api/v1/courses/{id}/assignments?include[]=all_dates` | Assignments + due dates |
| `GET` | `/api/v1/courses/{id}/students/submissions?student_ids[]=all&include[]=submission_history` | Every student's submissions/attempts for the course |
| `GET` | attachment `url` from a submission (redirects to Canvas file storage) | Download a submitted file |
| `GET` | `avatar_url` from the roster record | Optional student photo for the dashboard |

**By default the application performs no `POST`/`PUT`/`PATCH`/`DELETE` against any Canvas
resource.** It never modifies course content or user records, and it never writes grades unless
the instructor explicitly opts in.

### 3a. The one optional write path

If — and only if — the instructor sets `"allow_grade_posting": true` in their config **and**
runs the separate `--post-grades` command, the tool may call:

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/api/v1/courses/{id}/assignments/{aid}/submissions/update_grades` | Post scores the instructor entered in the local dashboard |
| `GET` | `/api/v1/progress/{id}` | Poll that bulk grade job to completion |

Constraints on this path, by design:

- It is **off by default** and requires a config change to enable.
- The dashboard UI **never** calls it. Typing a score in the dashboard writes only to a local
  file; publishing is always a deliberate, separate command.
- It requires an explicit typed confirmation at the terminal, after printing a diff of every
  score it is about to change.
- It refuses to overwrite a score that changed in Canvas since the tool last posted it.
- It writes only grades, only for the instructor's own assignments, using the instructor's own
  token — the same action they could take in the Canvas UI or via a gradebook CSV import.

## 4. Data‑at‑rest lifecycle

All artifacts are written under the single user's home directory on the local, FileVault‑encrypted
disk:

| Location | Contents | Lifecycle |
|---|---|---|
| `~/.canvasdash/config.json` | Access token + settings (`0600`) | Created at setup; user‑controlled |
| `~/.canvasdash/state.json` | "Already downloaded" bookkeeping | Rebuilds if deleted |
| `~/.canvasdash/grades.json` | Scores/comments typed into the dashboard (`0600`) — **FERPA data** | User deletes at will |
| `~/Canvas Offline Dashboard/Gradebook/` | Exported gradebook CSVs (FERPA data) | User deletes at will |
| `~/Canvas Offline Dashboard/Dashboard/` | Generated HTML dashboards (dashboard + per-assignment/detail pages) | User deletes at will |
| `~/.canvasdash/avatars/` | Cached student photos (FERPA data) | User deletes at will |
| `~/Canvas Offline Dashboard/<Course>/<Assignment>/` | Downloaded submission files (FERPA data) | User deletes at will |

- **Purge:** deleting `~/.canvasdash/` and `~/Canvas Offline Dashboard/` removes all cached student data and
  credentials. The tool re‑creates only what a subsequent run needs.
- **No hidden copies:** the tool writes nothing outside these paths and uploads nothing.
- **Student photos** are the most sensitive artifact; they are embedded into dashboard HTML as
  local data and cached on disk. Dashboards containing them should be treated as FERPA records and
  not shared. Photos can be disabled entirely with `student_photos: false`.

## 5. Execution environments

The tool always runs **the same Python package** (`python3 -m canvasdash`) — plain, inspectable `.py`
source under the user's own Python (only runtime dependency: `requests`). There is **no
frozen/obfuscated binary and no bundled third‑party code**; the items below differ only in how
that same command is launched:

- **Command line** — `python3 -m canvasdash` (macOS/Linux) or `python -m canvasdash` (Windows), typically
  from a project virtual environment.
- **One‑click launcher (optional).** On macOS, a small `osacompile`d AppleScript `.app` that just
  shells out to the same `python3 -m canvasdash` (a thin launcher, not a compiled binary; unsigned, so
  Gatekeeper prompts once on first open). On Windows, an optional shortcut / `.ps1` wrapper that
  runs the same command. Either way it's the same source you can review.
- **Scheduled run (optional).** A per‑user **launchd** agent (macOS) or **Task Scheduler** task
  (Windows) runs the tool at login / a set morning time — as the user (never root), with the
  user's own credentials, performing the same read‑only calls, and removable with a single
  command. No system‑level daemon or elevated privilege is used.

A signed, frozen, downloadable installer is possible future work; it is explicitly out of scope
here.

## 6. Supply chain

- Runtime dependency surface is intentionally tiny: **`requests`** (HTTPS client) plus the
  Python standard library. No web framework, no headless browser, no scraping/automation stack,
  no cloud SDKs.
- The source is distributed as readable `.py` files for inspection.

## 7. What this tool deliberately does **not** do

- No browser automation or credential scraping (it uses the official REST API only).
- No writing to Canvas at all in its default configuration — and even with grade posting
  enabled (§3a), no writes to anything other than the instructor's own assignment grades, and
  only on an explicit, confirmed command.
- No modification of course content, enrollments, assignments, or user records under any
  configuration.
- No outbound connection to anything other than the institution's own Canvas host and the file
  storage that host redirects downloads to.
- No listening socket reachable off‑device.
- No transmission of student data to the tool's author, Instructure, Anthropic, or any third
  party.

---

*Contact for questions or a source walkthrough: {{YOUR_NAME}} <{{YOUR_EMAIL}}>.*
