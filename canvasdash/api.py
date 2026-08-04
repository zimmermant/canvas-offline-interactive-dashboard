"""Thin REST client over the Canvas LMS public API.

Responsibilities:
  - attach the Bearer token to every request against our own Canvas host
  - follow RFC 5988 ``Link: …; rel="next"`` so callers always get the *complete* result set
  - retry with backoff on Canvas's throttling responses and on 5xx
  - stream file downloads to disk and return their SHA-256
"""
from __future__ import annotations

import hashlib
import os
import re
import time
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests

from .auth import TokenManager
from .config import Config
from .util import fs_path

RETRY_STATUSES = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 5
MAX_PAGES = 1000  # hard stop; guards against a paging loop
# Canvas signals throttling with a 403 whose *body* says so — a bare 403 means "you don't
# have permission", which must fail immediately instead of being retried five times.
RATE_LIMIT_MARKER = "rate limit exceeded"
# Canvas replenishes a per-token quota over time. Slow down before it runs dry.
LOW_QUOTA = 100.0
LOW_QUOTA_PAUSE_SECONDS = 1.0
# Canvas serves these when a user has no photo of their own.
DEFAULT_AVATAR_MARKERS = ("/images/messages/avatar-50.png", "/images/dotted_pic.png")


class APIError(Exception):
    pass


class CanvasClient:
    def __init__(
        self,
        config: Config,
        token_manager: TokenManager | None = None,
        session: requests.Session | None = None,
    ):
        self.config = config
        self.session = session or requests.Session()
        self.tokens = token_manager or TokenManager(config, self.session)

    # --- request plumbing -------------------------------------------------- #

    def _url(self, path: str) -> str:
        """Absolute URLs (attachment links, ``Link`` header pages) pass through; anything
        else is treated as a path on our Canvas host."""
        return path if path.startswith(("http://", "https://")) else self.config.base_url + path

    def _same_host(self, url: str) -> bool:
        try:
            return urlparse(url).netloc.lower() == urlparse(self.config.base_url).netloc.lower()
        except ValueError:
            return False

    def _auth_header(self, url: str) -> dict:
        """The Bearer token, but only for our own Canvas host.

        Submission attachments live on pre-signed cloud storage, which rejects requests
        carrying an unexpected ``Authorization`` header. ``requests`` drops the header
        across a cross-host redirect, but an attachment URL may already point off-host."""
        if not self._same_host(url):
            return {}
        return {"Authorization": f"Bearer {self.tokens.get_token()}"}

    def _auth_failed(self, path: str, resp) -> APIError:
        return APIError(
            f"{path} was rejected (HTTP {resp.status_code}). Your Canvas access token is "
            f"missing, mistyped, or has been revoked — generate a new one at "
            f"{self.config.base_url}/profile/settings and update your config."
        )

    def _respect_quota(self, resp) -> None:
        """Pause briefly when Canvas reports the token's quota running low, so a big
        course doesn't walk into a throttling 403 partway through a run."""
        try:
            remaining = float(_header(resp, "X-Rate-Limit-Remaining"))
        except (TypeError, ValueError):
            return
        if remaining < LOW_QUOTA:
            time.sleep(LOW_QUOTA_PAUSE_SECONDS)

    def _request(self, url: str, params: dict | None = None):
        """GET one URL with auth, throttling awareness, and retry. Returns the Response,
        or None on 404."""
        for attempt in range(MAX_ATTEMPTS):
            resp = self.session.get(url, headers=self._auth_header(url), params=params, timeout=60)

            if resp.status_code == 404:
                return None
            if resp.status_code == 401:
                raise self._auth_failed(f"GET {url}", resp)
            if _is_rate_limited(resp) or resp.status_code in RETRY_STATUSES:
                _backoff(attempt, resp)
                continue
            if not resp.ok:
                raise APIError(f"GET {url} failed (HTTP {resp.status_code}): {resp.text[:300]}")
            self._respect_quota(resp)
            return resp

        raise APIError(f"GET {url} failed after {MAX_ATTEMPTS} attempts")

    # --- public surface ---------------------------------------------------- #

    def get(self, path: str, params: dict | None = None):
        """GET a single resource. Returns parsed JSON, or None on 404."""
        resp = self._request(self._url(path), params=params)
        return resp.json() if resp is not None else None

    def get_all(self, path: str, params: dict | None = None) -> list:
        """GET every page of a paginated collection and return the combined items.

        Canvas returns a bare JSON array per page plus a ``Link`` header; its ``rel="next"``
        URL is absolute and already carries every query parameter, so it is re-issued
        verbatim with no params of our own."""
        results: list = []
        params = dict(params or {})
        params.setdefault("per_page", 100)

        url: str | None = self._url(path)
        next_params: dict | None = params
        seen_pages = 0
        while url and seen_pages < MAX_PAGES:
            resp = self._request(url, params=next_params)
            seen_pages += 1
            if resp is None:
                break
            data = resp.json()
            if isinstance(data, list):
                results.extend(data)
            elif data is not None:
                # Not a paginated collection — some endpoints answer with a single object.
                results.append(data)
            url = _next_link(resp)
            next_params = None
        return results

    def post(self, path: str, data: dict | None = None):
        """POST a form-encoded body and return the parsed JSON.

        The **only** caller is grade posting (`canvasdash/grades.py`), which is gated behind
        `allow_grade_posting` and an explicit confirmation — see docs/GRADEBOOK.md §0. Nothing
        else in the tool writes to Canvas."""
        url = self._url(path)
        for attempt in range(MAX_ATTEMPTS):
            resp = self.session.post(url, headers=self._auth_header(url), data=data, timeout=60)
            if resp.status_code == 401:
                raise self._auth_failed(f"POST {path}", resp)
            if _is_rate_limited(resp) or resp.status_code in RETRY_STATUSES:
                _backoff(attempt, resp)
                continue
            if not resp.ok:
                raise APIError(f"POST {path} failed (HTTP {resp.status_code}): {resp.text[:300]}")
            self._respect_quota(resp)
            return resp.json()

        raise APIError(f"POST {path} failed after {MAX_ATTEMPTS} attempts")

    def await_progress(self, progress: dict | None, timeout: float = 120.0) -> str:
        """Poll a Canvas Progress object to completion and return its final workflow_state.

        Canvas answers bulk grade updates asynchronously: the POST returns a Progress record and
        the work happens in the background, so "the request succeeded" is not the same as "the
        grades landed"."""
        if not progress:
            return "completed"      # nothing to track; treat as done
        url = progress.get("url") or f"/api/v1/progress/{progress.get('id')}"
        deadline = time.monotonic() + timeout
        state = progress.get("workflow_state") or "queued"
        while state in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(1.0)
            current = self.get(url) or {}
            state = current.get("workflow_state") or state
        return state

    def download_to(self, path: str, dest_path: Path) -> tuple:
        """Stream a file to ``dest_path``. Returns ``(sha256_hex, real_filename_or_None)``.

        ``path`` may be an API-relative path or an absolute URL — Canvas attachment ``url``
        values are absolute and usually redirect to pre-signed cloud storage.

        Canvas's ``display_name`` is trustworthy, so the caller normally already knows the
        filename; the name derived here from ``Content-Disposition`` (falling back to the
        final redirect URL's basename) is a backstop for attachments that lack one."""
        url = self._url(path)
        dest_path = Path(dest_path)
        os.makedirs(fs_path(dest_path.parent), exist_ok=True)
        for attempt in range(MAX_ATTEMPTS):
            resp = self.session.get(url, headers=self._auth_header(url), stream=True, timeout=180)
            if resp.status_code == 401:
                resp.close()
                raise self._auth_failed(f"Download {path}", resp)
            if _is_rate_limited(resp) or resp.status_code in RETRY_STATUSES:
                resp.close()
                _backoff(attempt, resp)
                continue
            if not resp.ok:
                resp.close()
                raise APIError(f"Download {path} failed (HTTP {resp.status_code})")
            real_name = _response_filename(resp)
            h = hashlib.sha256()
            with open(fs_path(dest_path), "wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        h.update(chunk)
            return h.hexdigest(), real_name

        raise APIError(f"Download {path} failed after {MAX_ATTEMPTS} attempts")

    def get_avatar(self, avatar_url: str):
        """Return (image_bytes, content_type) for a student's real photo, or None when
        Canvas is serving its generic placeholder (or the URL isn't an image at all).

        Unlike Blackboard, Canvas hands the avatar URL back on the user record itself, so
        there is no per-student lookup here — just the fetch."""
        if not avatar_url or any(m in avatar_url for m in DEFAULT_AVATAR_MARKERS):
            return None
        try:
            r = self.session.get(avatar_url, headers=self._auth_header(avatar_url),
                                 allow_redirects=True, timeout=30)
        except requests.RequestException:
            return None
        if not r.ok:
            return None
        ct = r.headers.get("Content-Type", "")
        if "svg" in ct or not ct.startswith("image/"):
            return None
        return (r.content, ct)


def _header(resp, name: str):
    """Case-insensitive header lookup that also works on the light fakes used in tests
    (``requests`` itself already returns a case-insensitive mapping)."""
    headers = getattr(resp, "headers", None) or {}
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return None


def _next_link(resp) -> str | None:
    """Return the RFC 5988 ``rel="next"`` URL from a Canvas paginated response, or None.

    The header looks like::

        Link: <https://…/courses?page=2&per_page=100>; rel="next", <…>; rel="last"

    Canvas documents these URLs as opaque, so they are re-issued exactly as given."""
    link = _header(resp, "Link") or ""
    for part in link.split(","):
        segments = part.split(";")
        url = segments[0].strip()
        if len(segments) < 2 or not (url.startswith("<") and url.endswith(">")):
            continue
        for attr in segments[1:]:
            key, _, value = attr.partition("=")
            if key.strip().lower() == "rel" and value.strip().strip("\"'").lower() == "next":
                return url[1:-1]
    return None


def _is_rate_limited(resp) -> bool:
    """True when Canvas is throttling us.

    Canvas answers an exhausted quota with **403 and "Rate Limit Exceeded" in the body**,
    which is why the status code alone can't be trusted: a plain 403 means the token's
    owner doesn't teach that course, and retrying that just wastes five round trips."""
    status = getattr(resp, "status_code", None)
    if status == 429:
        return True
    if status != 403:
        return False
    try:
        return RATE_LIMIT_MARKER in (resp.text or "").lower()
    except Exception:  # noqa: BLE001 - an unreadable body just means "not a rate limit"
        return False


def _response_filename(resp: requests.Response):
    """Extract the original filename from a download response, or None.

    Preference order: RFC 5987 ``filename*=UTF-8''...`` (handles non-ASCII), then plain
    ``filename="..."``/``filename=token``, then the basename of the final (post-redirect) URL.
    """
    cd = resp.headers.get("Content-Disposition", "") or ""
    m = re.search(r"filename\*\s*=\s*[Uu][Tt][Ff]-8''([^;]+)", cd)
    if m:
        name = unquote(m.group(1)).strip().strip('"')
        if name:
            return name
    m = re.search(r'filename\s*=\s*"([^"]*)"', cd)
    if m and m.group(1).strip():
        return m.group(1).strip()
    m = re.search(r"filename\s*=\s*([^;]+)", cd)
    if m and m.group(1).strip().strip('"'):
        return m.group(1).strip().strip('"')
    try:
        name = unquote(urlparse(resp.url or "").path.rsplit("/", 1)[-1]).strip()
        return name or None
    except (ValueError, AttributeError):
        return None


def _backoff(attempt: int, resp) -> None:
    retry_after = _header(resp, "Retry-After")
    if retry_after and str(retry_after).isdigit():
        time.sleep(min(int(retry_after), 30))
    else:
        time.sleep(min(2 ** attempt, 30))
