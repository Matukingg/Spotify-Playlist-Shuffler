"""Authorization Code + PKCE, with the token cached on disk and refreshed automatically."""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import httpx

AUTHORIZE_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"


class NotAuthenticated(Exception):
    pass


class Auth:
    def __init__(self, client_id: str, redirect_uri: str, scopes: str, cache: Path):
        self.client_id, self.redirect_uri, self.scopes, self.cache = client_id, redirect_uri, scopes, cache
        self._pending: dict[str, str] = {}      # state -> code_verifier
        self._lock = threading.Lock()
        self._token: dict | None = None
        if cache.exists():
            try:
                self._token = json.loads(cache.read_text())
            except ValueError:
                self._token = None

    # ----- login flow -----
    def login_url(self) -> str:
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        state = secrets.token_urlsafe(16)
        self._pending[state] = verifier
        return AUTHORIZE_URL + "?" + urlencode({
            "client_id": self.client_id, "response_type": "code", "redirect_uri": self.redirect_uri,
            "scope": self.scopes, "state": state, "code_challenge_method": "S256",
            "code_challenge": challenge,
        })

    def exchange(self, code: str, state: str) -> None:
        verifier = self._pending.pop(state, None)
        if verifier is None:
            raise NotAuthenticated("Unknown or expired login state, try connecting again.")
        self._token_request({"grant_type": "authorization_code", "code": code,
                             "redirect_uri": self.redirect_uri, "client_id": self.client_id,
                             "code_verifier": verifier})

    # ----- token access -----
    @property
    def logged_in(self) -> bool:
        return bool(self._token)

    def access_token(self) -> str:
        if not self._token:
            raise NotAuthenticated("Not connected to Spotify.")
        if self._token.get("expires_at", 0) - 60 < time.time():
            self.refresh()
        return self._token["access_token"]

    def refresh(self, force: bool = False) -> None:
        with self._lock:
            if not self._token or not self._token.get("refresh_token"):
                raise NotAuthenticated("Session expired, connect again.")
            if not force and self._token.get("expires_at", 0) - 60 > time.time():
                return  # another thread already refreshed it
            self._token_request({"grant_type": "refresh_token", "client_id": self.client_id,
                                 "refresh_token": self._token["refresh_token"]})

    def logout(self) -> None:
        self._token = None
        self.cache.unlink(missing_ok=True)

    def _token_request(self, data: dict) -> None:
        r = httpx.post(TOKEN_URL, data=data, timeout=30)
        if r.status_code != 200:
            if data["grant_type"] == "refresh_token":
                self.logout()
            raise NotAuthenticated(f"Spotify token error {r.status_code}: {r.text[:200]}")
        tok = r.json()
        if "refresh_token" not in tok and self._token:
            tok["refresh_token"] = self._token.get("refresh_token")
        tok["expires_at"] = time.time() + tok.get("expires_in", 3600)
        self._token = tok
        self.cache.parent.mkdir(parents=True, exist_ok=True)
        self.cache.write_text(json.dumps(tok))
        self.cache.chmod(0o600)
