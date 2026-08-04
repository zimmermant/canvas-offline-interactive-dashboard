"""Small shared helpers: filesystem-safe names, hashing, date parsing, HTML flattening."""
from __future__ import annotations

import hashlib
import html
import os
import re
from datetime import datetime, timezone
from pathlib import Path


def fs_path(p) -> str:
    """A path string safe for very long (>260-char) paths on Windows.

    Windows' legacy MAX_PATH (260) limit makes ``open()``/``os`` calls fail on deep submission
    paths (e.g. ``Canvas Offline Dashboard/LongCourse/LongAssignment/Last_First_user_longfile_nocomments.py``).
    Prefixing an *absolute* path with the extended-length marker (``\\\\?\\``) lifts that limit.
    Use this only at the point of a filesystem call (open, os.replace, os.makedirs); never store
    it, display it, or build dashboard links from it. No-op on macOS/Linux.
    """
    s = os.fspath(p)
    if os.name != "nt":
        return s
    abspath = os.path.abspath(s)
    if abspath.startswith("\\\\?\\"):
        return abspath
    if abspath.startswith("\\\\"):          # UNC share \\server\share -> \\?\UNC\server\share
        return "\\\\?\\UNC\\" + abspath[2:]
    return "\\\\?\\" + abspath


def sanitize(name: str, max_len: int = 150) -> str:
    """Make an arbitrary string safe to use as a single path component."""
    name = (name or "").strip()
    # Replace anything that isn't a word char, dot, dash, or space.
    name = re.sub(r"[^\w.\- ]", "_", name, flags=re.UNICODE)
    name = re.sub(r"\s+", " ", name).strip()
    name = name.strip(". ")  # avoid trailing dots/spaces (Windows-hostile, also tidy)
    return name[:max_len] or "unnamed"


def parse_dt(value: str | None) -> datetime | None:
    """Parse a Canvas ISO-8601 timestamp (e.g. '2026-09-08T15:35:05Z')."""
    if not value:
        return None
    try:
        s = value
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(fs_path(path), "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


# Tags whose boundaries are real line breaks in the rendered text.
_BLOCK_TAGS = r"br|/?p|/?div|/?li|/?tr|/?h[1-6]|/?blockquote|/?pre"


def html_to_text(markup: str) -> str:
    """Flatten a Canvas rich-text submission body into readable plain text.

    Canvas stores an ``online_text_entry`` submission as HTML in ``body``. Saving that raw
    would leave the instructor reading tags, so block-level tags become newlines, every
    other tag is dropped, and entities are decoded. A body that contains no markup at all
    is returned as-is.
    """
    if not markup:
        return ""
    if "<" not in markup:
        return markup.strip()
    text = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>", " ", markup)
    text = re.sub(rf"(?i)<\s*(?:{_BLOCK_TAGS})\s*/?\s*>", "\n", text)
    text = re.sub(r"(?s)<[^>]+>", "", text)
    text = html.unescape(text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()
