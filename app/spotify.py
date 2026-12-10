"""Minimal Spotify Web API client (httpx), using the 2026 /items endpoints."""
from __future__ import annotations

import time

import httpx

from .auth import Auth

API = "https://api.spotify.com/v1"
MAX_WAIT = 120   # don't sleep longer than this on a 429; report instead


class SpotifyError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


class Spotify:
    def __init__(self, auth: Auth):
        self.auth = auth
        self.http = httpx.Client(timeout=30)

    def request(self, method: str, path: str, **kw):
        url = path if path.startswith("http") else API + path
        refreshed = False
        for attempt in range(8):
            r = self.http.request(method, url, headers={"Authorization": f"Bearer {self.auth.access_token()}"}, **kw)
            if r.status_code == 429:
                try:
                    wait = int(r.headers.get("Retry-After", "2"))
                except ValueError:
                    wait = 2
                if wait > MAX_WAIT:
                    raise SpotifyError(429, f"Spotify rate limit: retry in {wait // 60} min (quota exceeded).")
                time.sleep(wait + 0.5)
                continue
            if r.status_code == 401 and not refreshed:
                self.auth.refresh(force=True)
                refreshed = True
                continue
            if r.status_code >= 500 and attempt < 3:
                time.sleep(1 + attempt)
                continue
            if r.status_code >= 400:
                try:
                    msg = r.json().get("error", {}).get("message") or r.text
                except ValueError:
                    msg = r.text
                raise SpotifyError(r.status_code, f"Spotify {r.status_code}: {msg}")
            return r.json() if r.content else {}
        raise SpotifyError(429, "Spotify kept rate-limiting; try again in a minute.")

    def paginate(self, path: str, params: dict | None = None) -> list[dict]:
        out, page = [], self.request("GET", path, params=params)
        while True:
            out.extend(page.get("items") or [])
            if not page.get("next"):
                return out
            page = self.request("GET", page["next"])

    # ----- endpoints -----
    def me(self) -> dict:
        return self.request("GET", "/me")

    def my_playlists(self) -> list[dict]:
        return [p for p in self.paginate("/me/playlists", {"limit": 50}) if p]

    def playlist(self, pid: str) -> dict:
        return self.request("GET", f"/playlists/{pid}", params={"additional_types": "track,episode"})

    def playlist_items(self, pid: str) -> list[dict]:
        return self.paginate(f"/playlists/{pid}/items", {"limit": 100, "additional_types": "track,episode"})

    def album_tracks(self, album_id: str) -> list[dict]:
        return self.paginate(f"/albums/{album_id}/tracks", {"limit": 50})

    def album(self, album_id: str) -> dict:
        return self.request("GET", f"/albums/{album_id}")

    def search(self, q: str, types: str = "album,artist", offset: int = 0) -> dict:
        # 2026: search limit is 1-10 per type, and offset + limit <= 1000
        return self.request("GET", "/search", params={"q": q, "type": types, "limit": 10,
                                                     "offset": min(offset, 990)})

    def artist_albums(self, artist_id: str, groups: str = "album", max_items: int = 300) -> list[dict]:
        out, page = [], self.request("GET", f"/artists/{artist_id}/albums",
                                     params={"include_groups": groups, "limit": 10})
        while True:
            out.extend(a for a in page.get("items") or [] if a)
            if not page.get("next") or len(out) >= max_items:
                return out
            page = self.request("GET", page["next"])

    def create_playlist(self, name: str, public: bool, description: str = "") -> dict:
        return self.request("POST", "/me/playlists",
                            json={"name": name, "public": public, "description": description})

    def replace_items(self, pid: str, uris: list[str]) -> None:
        """PUT the first 100 (replaces everything), then POST the rest in order, 100 at a time."""
        self.request("PUT", f"/playlists/{pid}/items", json={"uris": uris[:100]})
        for i in range(100, len(uris), 100):
            self.request("POST", f"/playlists/{pid}/items", json={"uris": uris[i:i + 100]})
