"""Download a submitted attempt's files (and text submission) to disk.

Behavior (per the confirmed spec):
  - Files go to  <output_dir>/<Course>/<Assignment>/<Last_First_login>_<filename>
  - Identical file already on disk  -> skipped
  - A changed file (different hash)  -> saved alongside, never overwriting (keeps both)
  - Text / online-text submissions  -> saved as <Last_First_login>_submission_text.txt
  - URL submissions                 -> saved as <Last_First_login>_submitted_url.txt
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .api import APIError, CanvasClient
from .codeproc import ensure_stripped_copy, make_stripped_copy
from .discover import Course, NameInfo
from .state import State
from .util import fs_path, html_to_text, sanitize, sha256_bytes, sha256_file


@dataclass
class SavedItem:
    filename: str
    skipped: bool = False
    changed_version: bool = False
    derived: bool = False  # a generated artifact (e.g. comment-stripped code copy)
    path: str = ""         # absolute path on disk (for building clickable links)


def _versioned(path: Path) -> Path:
    """Return a sibling path with a timestamp suffix, to keep a changed file's prior copy."""
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return path.with_name(f"{path.stem}__changed_{stamp}{path.suffix}")


def process_attempt(
    client: CanvasClient,
    course: Course,
    assignment_name: str,
    attempt: dict,
    name: NameInfo,
    state: State,
    output_dir: Path,
    strip_docstrings: bool = False,
    attempt_key: str = "",
) -> list[SavedItem]:
    """Save everything one attempt contains.

    ``attempt`` is a Canvas submission (or one entry of its ``submission_history``).
    ``attempt_key`` is the caller's stable identity for it — Canvas has no attempt id, so the
    key is built from (course, assignment, user, attempt number) by ``discover.attempt_key``.
    """
    att_state = state.attempt(attempt_key)
    file_hashes: dict = att_state["files"]
    saved: list[SavedItem] = []

    dest_dir = Path(output_dir) / course.label / sanitize(assignment_name)
    os.makedirs(fs_path(dest_dir), exist_ok=True)

    # Canvas puts every uploaded file here, including ones a student attached inside a rich
    # text entry — there is no second place to look and no signed-link parsing to do.
    for fmeta in attempt.get("attachments") or []:
        file_id = str(fmeta.get("id", "")).strip()
        url = (fmeta.get("url") or "").strip()
        if not url:
            # A media/recorded submission has no downloadable file behind it. The attempt is
            # still counted as submitted upstream; just skip the attachment.
            continue
        # Canvas's display_name is the student's actual filename, so unlike Blackboard it is
        # the primary source; the download response is only consulted if it's missing.
        original = (fmeta.get("display_name") or fmeta.get("filename") or "").strip()
        _fetch_file(client, url, dest_dir, name,
                    state_key=file_id or f"url_{sha256_bytes(url.encode('utf-8'))[:16]}",
                    original_hint=original, file_hashes=file_hashes, saved=saved,
                    strip_docstrings=strip_docstrings, prefer_hint=bool(original))

    # Typed / online-text submission: save the PLAIN text (tags stripped) only when there is
    # meaningful prose, so a submission that is *only* an attached file no longer leaves a
    # noise ``_submission_text.txt`` full of HTML.
    raw_text = attempt.get("body") or ""
    body_text = html_to_text(raw_text)
    if body_text:
        text_hash = sha256_bytes(raw_text.encode("utf-8"))
        if att_state.get("text_sha") != text_hash:
            text_path = dest_dir / sanitize(f"{name.label}_submission_text.txt")
            if os.path.exists(fs_path(text_path)) and att_state.get("text_sha") is not None:
                text_path = _versioned(text_path)
            with open(fs_path(text_path), "w", encoding="utf-8") as f:
                f.write(body_text)
            att_state["text_sha"] = text_hash
            saved.append(SavedItem(filename=text_path.name, path=str(text_path)))

    # An ``online_url`` submission is just a link (a Colab notebook, a hosted report). There
    # is no file to fetch, so record the URL itself rather than showing the student as having
    # turned in nothing.
    submitted_url = (attempt.get("url") or "").strip()
    if submitted_url:
        url_hash = sha256_bytes(submitted_url.encode("utf-8"))
        if att_state.get("url_sha") != url_hash:
            url_path = dest_dir / sanitize(f"{name.label}_submitted_url.txt")
            if os.path.exists(fs_path(url_path)) and att_state.get("url_sha") is not None:
                url_path = _versioned(url_path)
            with open(fs_path(url_path), "w", encoding="utf-8") as f:
                f.write(submitted_url + "\n")
            att_state["url_sha"] = url_hash
            saved.append(SavedItem(filename=url_path.name, path=str(url_path)))

    return saved


def _fetch_file(
    client: CanvasClient,
    url: str,
    dest_dir: Path,
    name: NameInfo,
    *,
    state_key: str,
    original_hint,
    file_hashes: dict,
    saved: list,
    strip_docstrings: bool,
    prefer_hint: bool = True,
) -> None:
    """Download one attachment to ``dest_dir`` and record it.

    Downloads first to a temp file, then renames to ``<Last_First_login>_<original>``.
    An identical existing file is skipped (but its ``_nocomments`` copy is ensured); a
    changed file is kept alongside the old one rather than overwriting it.
    """
    tmp = dest_dir / (sanitize(f"dl_{state_key}") + ".part")
    try:
        new_hash, real_name = client.download_to(url, tmp)
    except APIError:
        # One inaccessible attachment shouldn't abort the attempt; nothing is marked done
        # for it, so the next run retries.
        _remove(tmp)
        return
    original = (original_hint if prefer_hint else None) or real_name or original_hint \
        or f"file_{state_key}"
    final = dest_dir / sanitize(f"{name.label}_{original}")

    # Already have an identical copy at the target name? Skip the download itself, but make sure
    # the comment-stripped copy exists (e.g. added in a later version).
    if os.path.exists(fs_path(final)) and sha256_file(final) == new_hash:
        _remove(tmp)
        file_hashes[state_key] = new_hash
        saved.append(SavedItem(filename=final.name, skipped=True, path=str(final)))
        stripped = ensure_stripped_copy(final, strip_docstrings=strip_docstrings)
        if stripped is not None:
            saved.append(SavedItem(filename=stripped.name, derived=True, path=str(stripped)))
        return

    # Target name exists but content differs -> keep both.
    changed = False
    if os.path.exists(fs_path(final)):
        final = _versioned(final)
        changed = True

    os.replace(fs_path(tmp), fs_path(final))
    file_hashes[state_key] = new_hash
    saved.append(SavedItem(filename=final.name, changed_version=changed, path=str(final)))

    # For Python submissions, also write a comment-stripped copy alongside.
    stripped = make_stripped_copy(final, strip_docstrings=strip_docstrings)
    if stripped is not None:
        saved.append(SavedItem(filename=stripped.name, derived=True,
                               changed_version=changed, path=str(stripped)))


def _remove(path: Path) -> None:
    """Delete a file if it exists (long-path safe), ignoring 'already gone'."""
    try:
        os.remove(fs_path(path))
    except FileNotFoundError:
        pass
