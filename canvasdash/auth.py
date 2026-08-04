"""Authentication for the Canvas LMS REST API.

Canvas authenticates with a plain bearer token. The instructor generates their own
**personal access token** (Canvas → Account → Settings → "+ New Access Token") and pastes
it into the config: no developer-app registration, no institutional approval step, and no
browser redirect. That is what makes unattended, run-at-login automation possible, and it
means the tool can never see more than the instructor themselves can.

A manually generated token has no expiry unless the user sets one, so there is nothing to
refresh and nothing to cache on disk. If an institution disables manual token generation,
this module is the seam where the admin-issued Developer Key + authorization-code flow
(with its refresh token) would go; the rest of the codebase only depends on
``TokenManager.get_token()``.
"""
from __future__ import annotations

import requests

from .config import Config


class AuthError(Exception):
    pass


class TokenManager:
    def __init__(self, config: Config, session: requests.Session | None = None):
        self.config = config
        self.session = session or requests.Session()

    def get_token(self) -> str:
        token = (self.config.access_token or "").strip()
        if not token:
            raise AuthError(
                "No Canvas access token configured. Generate one at "
                f"{self.config.base_url}/profile/settings (Approved Integrations → "
                '"+ New Access Token") and put it in the config as "access_token".'
            )
        return token

    def invalidate(self) -> None:
        """No-op. A personal access token is static — there is nothing to refresh, so a
        401 means the token is wrong or was revoked, not that it went stale."""
