"""Persistent run-to-run state.

This is what lets the dashboard tell you about each event exactly once:
  - which attempts have already been downloaded,
  - which late arrivals have already been flagged,
  - which assignments have already had their initial "this came due" missing report,
  - file hashes (to skip unchanged files and keep changed ones), and
  - when the weekly outstanding-missing roundup last ran.

Version 2 is the Canvas layout. Canvas has no attempt id, so an attempt is identified by
``<course_id>:<assignment_id>:<user_id>:<attempt_number>`` (see ``discover.attempt_key``) and
an assignment by its Canvas id. A version-1 file holds Blackboard pk1 ids that mean nothing
here, so it is discarded rather than migrated — the next run simply re-downloads.
"""
from __future__ import annotations

import json
from pathlib import Path

STATE_VERSION = 2


class State:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: dict = {
            "version": STATE_VERSION,
            "last_run": None,
            "last_weekly_roundup": None,
            # attemptKey    -> {downloaded, late_reported, files: {attachmentId: sha256}, text_sha, url_sha}
            "attempts": {},
            # assignmentId  -> {due, due_report_done}
            "assignments": {},
        }
        if self.path.exists():
            try:
                loaded = json.loads(self.path.read_text())
                if isinstance(loaded, dict) and loaded.get("version") == STATE_VERSION:
                    self.data.update(loaded)
            except (json.JSONDecodeError, OSError):
                pass  # start fresh rather than crash on a corrupt state file

    # --- accessors that lazily create sub-records ---
    def attempt(self, attempt_key: str) -> dict:
        return self.data["attempts"].setdefault(
            attempt_key,
            {"downloaded": False, "late_reported": False, "files": {},
             "text_sha": None, "url_sha": None},
        )

    def assignment(self, assignment_id: str) -> dict:
        return self.data["assignments"].setdefault(
            assignment_id, {"due": None, "due_report_done": False})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, indent=2, sort_keys=True))
        tmp.replace(self.path)  # atomic on POSIX
