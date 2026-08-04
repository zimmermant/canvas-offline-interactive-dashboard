# SETUP — Get your Canvas access token

This tool uses **your own** Canvas credentials. There is no shared account, no vendor cloud,
and — unlike the Blackboard version this replaces — **nothing for campus IT to approve.** You
generate a personal access token yourself, in Canvas, in about a minute.

You will end up with **two values** that you give to the app:

| Value | Example | Where it comes from |
|---|---|---|
| **Canvas Base URL** | `https://canvas.yourschool.edu` | your browser's address bar (Step 1) |
| **Access token** | `7~AbCd…` | Canvas → Account → Settings (Step 2) — **secret, never share** |

---

## Step 1 — Find your Canvas Base URL

The Base URL is the address you use to log into Canvas, with nothing after the hostname.

1. Log into Canvas in your browser the way you normally do.
2. Look at the address bar. Keep the `https://` and the hostname; drop everything after it.

Common shapes:

- `https://canvas.yourschool.edu`
- `https://yourschool.instructure.com`
- `https://learn.yourschool.edu`

Example: if your browser shows `https://canvas.yourschool.edu/courses/12345/assignments`,
your Base URL is `https://canvas.yourschool.edu`.

## Step 2 — Generate a personal access token

1. In Canvas, click **Account** (the leftmost sidebar item) → **Settings**.
2. Scroll to **Approved Integrations** and click **+ New Access Token**.
3. Fill in:
   - **Purpose:** e.g. `Offline submission dashboard` — this is just a label for you.
   - **Expires:** leave **blank** for a token that doesn't expire. If your institution
     requires an expiry, pick a date past the end of the term and set a reminder — the tool
     will start failing with HTTP 401 the moment it lapses.
4. Click **Generate Token**.
5. **Copy the token now.** Canvas shows the full value exactly once. If you lose it, delete
   that token and generate a new one; there is no way to view it again.

> **What this token can do:** exactly what *you* can do in Canvas, and nothing more. It carries
> your own permissions, so it can only reach the courses you teach. That is a meaningfully
> tighter scope than an admin-granted integration, which is entitled at the account level.

> **If your institution has disabled manual token generation,** you will not see the
> "+ New Access Token" button. In that case ask your Canvas admin for a **Developer Key**
> instead, and see the note at the bottom of `docs/CONFIGURATION.md` — that path needs a code
> change in `canvasdash/auth.py`, which is deliberately isolated for exactly this reason.

## Step 3 — Enter your credentials into the app

Run the guided setup once:

```bash
python3 install/setup_config.py
```

It creates `~/.canvasdash/config.json` from a template (permissions `600`) and opens it in your
editor so you can paste the token in and save. Add `--interactive` to type the values at
prompts instead, with the token masked. Re-running never overwrites an existing config.

Or copy `config.example.json` by hand — see `CONFIGURATION.md`.

## Step 4 — Verify

```bash
python3 -m canvasdash --check
```

This authenticates, prints **whose** token is configured, lists the courses you teach with
their exact term names, and downloads nothing. If it prints your courses, you are done.

The term names it prints are the strings to copy into `term_filter` in your config if you want
to narrow the tool to a single semester (recommended).

---

### Troubleshooting

| Symptom | Meaning / fix |
|---|---|
| **HTTP 401** | The token is mistyped, was truncated on paste, has expired, or was deleted in Canvas. Generate a fresh one and re-run `setup_config.py`. |
| **HTTP 403 on a course** | You aren't an active teacher in that course, or Canvas withholds a field (e.g. `login_id`) from your role. |
| **"0 courses found"** | `term_filter` or `course_filter` is excluding everything, or the courses are unpublished. Run `--check` and compare the term names it prints against your config. |
| **Rate Limit Exceeded** | Canvas throttled a large run. The tool backs off and retries automatically; if it persists, narrow `term_filter` so fewer courses are fetched per run. |

### Security reminders

- Your **access token is a password** — it grants your full Canvas access. Never email it,
  paste it into a ticket, commit it to a repository, or share it with anyone, including IT.
- The app stores it in a file readable only by your user account
  (`~/.canvasdash/config.json`, permissions `600`). Do not loosen those permissions.
- If you suspect it leaked, go to Canvas → Account → Settings, **delete** that token under
  Approved Integrations, generate a new one, and re-run the setup. Deleting it takes effect
  immediately.
