"""End-to-end flow against an in-memory fake of the Spotify client."""
import copy
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, server
from app.spotify import SpotifyError

FIX = Path(__file__).parent / "fixtures"


class FakeSpotify:
    def __init__(self):
        self.items_by_uri = {}
        self.lists = {}
        self.meta = {}
        self.n = 0
        self.corrupt_next_write = False
        raw = json.loads((FIX / "mixed.json").read_text())["items"]
        self._add_playlist("P1", "Mixed", raw, owner="me")
        self._add_playlist("P2", "Theirs", raw[:5], owner="someone")

    def _add_playlist(self, pid, name, raw, owner):
        for it in raw:
            if it.get("item"):
                self.items_by_uri[it["item"]["uri"]] = it
        self.lists[pid] = [copy.deepcopy(it) for it in raw]
        self.meta[pid] = {"id": pid, "name": name, "public": True, "collaborative": False,
                          "owner": {"id": owner, "display_name": owner}, "images": [], "snapshot_id": "s0",
                          "external_urls": {"spotify": f"https://open.spotify.com/playlist/{pid}"}}

    def _bump(self, pid):
        self.n += 1
        self.meta[pid]["snapshot_id"] = f"s{self.n}"

    # client API used by the server
    def me(self):
        return {"id": "me", "display_name": "Me"}

    def my_playlists(self):
        return [{**m, "items": {"total": len(self.lists[m["id"]])}} for m in self.meta.values()]

    def playlist(self, pid):
        return {**self.meta[pid], "items": {"total": len(self.lists[pid])}}

    def playlist_items(self, pid):
        return copy.deepcopy(self.lists[pid])

    NEW = {"id": "W", "name": "Wish", "artists": [{"name": "Floyd"}], "release_date": "1975-09-12",
           "release_date_precision": "day", "total_tracks": 3, "album_type": "album", "images": []}

    def search(self, q, types, offset=0):
        return {"artists": {"items": [{"id": "FL", "name": "Floyd", "images": []}]},
                "albums": {"items": [self.NEW], "next": None}}

    def artist_albums(self, aid, groups="album"):
        return [self.NEW]

    def album(self, album_id):
        return self.NEW

    def album_tracks(self, album_id):
        if album_id == "W":
            return [{"uri": f"spotify:track:w{i}", "name": f"W{i}", "artists": [{"name": "Floyd"}],
                     "disc_number": 1, "track_number": i, "duration_ms": 300000} for i in (3, 1, 2)]
        if album_id != "A":
            return []
        return [{"uri": f"spotify:track:a{i}", "name": f"A{i}", "artists": [{"name": "The Zebras"}],
                 "disc_number": 1, "track_number": i, "duration_ms": 200000} for i in range(1, 7)]

    def create_playlist(self, name, public, description=""):
        pid = f"N{len(self.lists)}"
        self.lists[pid] = []
        self.meta[pid] = {"id": pid, "name": name, "public": public, "owner": {"id": "me"}, "images": [],
                          "snapshot_id": "s0", "external_urls": {}}
        return self.meta[pid]

    def replace_items(self, pid, uris):
        if any(u.startswith("spotify:local:") for u in uris):
            raise SpotifyError(400, "can't add local files")
        items = []
        for u in uris:
            it = self.items_by_uri.get(u)
            if it is None and u.startswith("spotify:track:w"):
                n = int(u[-1])
                it = self.items_by_uri[u] = {"added_at": "", "item": {
                    "type": "track", "uri": u, "name": f"W{n}", "artists": [{"name": "Floyd"}],
                    "album": self.NEW, "disc_number": 1, "track_number": n, "duration_ms": 300000}}
            if it is None:   # e.g. a track added from album_tracks
                n = int(u.rsplit("a", 1)[-1])
                base = copy.deepcopy(self.items_by_uri["spotify:track:a1"])
                base["item"].update(uri=u, name=f"A{n}", track_number=n)
                it = self.items_by_uri[u] = base
            items.append(copy.deepcopy(it))
        if self.corrupt_next_write:
            self.corrupt_next_write = False
            items = items[1:] + items[:1]
        self.lists[pid] = items
        self._bump(pid)


@pytest.fixture
def client(tmp_path, monkeypatch):
    fake = FakeSpotify()
    monkeypatch.setattr(server, "sp", fake)
    monkeypatch.setattr(server, "_me", {})
    monkeypatch.setattr(config, "BACKUP_DIR", tmp_path / "backups")
    monkeypatch.setattr(config, "CLIENT_ID", "x")
    server.STATE.clear()
    server.LAST_APPLY.clear()
    c = TestClient(server.app, base_url="http://127.0.0.1:8888")
    c.fake = fake
    return c


def test_list_and_preview(client):
    pls = {p["id"]: p for p in client.get("/api/playlists").json()}
    assert pls["P1"]["editable"] and not pls["P2"]["editable"]
    client.post("/api/playlists/P1/load")
    p = client.post("/api/playlists/P1/preview", json={"mode": "date"}).json()
    assert [b["group"] for b in p["blocks"] if b["kind"] == "album"] == ["E", "B", "C", "A"]
    assert p["stats"]["albums"] == 4


def test_create_new_and_verify(client):
    snap = client.post("/api/playlists/P1/load").json()["snapshot_id"]
    r = client.post("/api/playlists/P1/apply", json={"options": {"mode": "artist", "loose_mode": "move"},
                                                     "target": "new", "snapshot_id": snap}).json()
    assert r["ok"], r
    assert [t["name"] for t in r["targets"]] == ["Mixed · by artist", "Mixed · loose"]
    assert r["backup"] is None
    assert client.fake.lists["P1"][0]["item"]["uri"] == "spotify:track:a3"   # original untouched


def test_overwrite_requires_confirmation_and_backs_up(client):
    snap = client.post("/api/playlists/P1/load").json()["snapshot_id"]
    body = {"options": {"mode": "date"}, "target": "overwrite", "snapshot_id": snap}
    r = client.post("/api/playlists/P1/apply", json=body)
    assert r.status_code == 400 and r.json()["code"] == "confirm_local"
    r = client.post("/api/playlists/P1/apply", json={**body, "confirm_local_loss": True}).json()
    assert r["ok"], r
    assert len(client.get("/api/playlists/P1/backups").json()) == 1
    # restore the backup
    r = client.post("/api/playlists/P1/restore", json={"file": r["backup"]}).json()
    assert r["ok"] and r["skipped_local"] == 1
    assert len(client.get("/api/playlists/P1/backups").json()) == 2   # safety backup before restore


def test_overwrite_detects_remote_change(client):
    snap = client.post("/api/playlists/P1/load").json()["snapshot_id"]
    client.fake._bump("P1")
    r = client.post("/api/playlists/P1/apply", json={"options": {}, "target": "overwrite",
                                                     "snapshot_id": snap, "confirm_local_loss": True})
    assert r.status_code == 409 and r.json()["code"] == "changed"


def test_cannot_overwrite_others(client):
    client.post("/api/playlists/P2/load")
    r = client.post("/api/playlists/P2/apply", json={"options": {}, "target": "overwrite"})
    assert r.status_code == 403


def test_verification_failure_and_retry(client):
    client.post("/api/playlists/P1/load")
    client.fake.corrupt_next_write = True
    r = client.post("/api/playlists/P1/apply", json={"options": {"mode": "date"}, "target": "new"}).json()
    assert not r["ok"]
    failed = {c["name"] for c in r["targets"][0]["checks"] if not c["ok"]}
    assert "Track sequence matches exactly" in failed
    r = client.post("/api/playlists/P1/retry").json()
    assert r["ok"], r


def test_complete_albums(client):
    client.post("/api/playlists/P1/load")
    miss = client.post("/api/playlists/P1/missing", json={}).json()
    assert [t["uri"] for m in miss for t in m["tracks"]] == ["spotify:track:a6"]
    p = client.post("/api/playlists/P1/preview", json={"mode": "date", "additions": ["spotify:track:a6"]}).json()
    a = next(b for b in p["blocks"] if b["group"] == "A")
    assert [t["name"] for t in a["tracks"]] == ["A1", "A2", "A3", "A4", "A5", "A6"]
    r = client.post("/api/playlists/P1/apply", json={"options": {"mode": "date", "additions": ["spotify:track:a6"]},
                                                     "target": "new"}).json()
    assert r["ok"], r


def test_backup_path_traversal(client):
    r = client.post("/api/playlists/P1/restore", json={"file": "../../etc/passwd"})
    assert r.status_code == 404


def test_localhost_redirects_to_loopback(client):
    c = TestClient(server.app, base_url="http://localhost:8888")
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"].startswith("http://127.0.0.1:8888")


def test_search_and_add_whole_album(client):
    client.post("/api/playlists/P1/load")
    res = client.get("/api/search", params={"q": "floyd"}).json()
    assert res["artists"][0]["name"] == "Floyd" and res["albums"][0]["id"] == "W"
    assert client.get("/api/artists/FL/albums").json()[0]["name"] == "Wish"
    add = client.post("/api/playlists/P1/albums/W").json()
    assert add["count"] == 3
    opts = {"mode": "date", "additions": add["uris"]}
    p = client.post("/api/playlists/P1/preview", json=opts).json()
    w = next(b for b in p["blocks"] if b["group"] == "W")
    assert [t["name"] for t in w["tracks"]] == ["W1", "W2", "W3"]
    r = client.post("/api/playlists/P1/apply", json={"options": opts, "target": "new"}).json()
    assert r["ok"], r


def test_remove_existing_album(client):
    client.post("/api/playlists/P1/load")
    p = client.post("/api/playlists/P1/preview", json={"remove_albums": ["A"]}).json()
    assert p["present_albums"]["A"]["count"] == 5          # still reported as present
    assert all(b["group"] != "A" for b in p["blocks"])
    assert sum(e["reason"] == "album removed" for e in p["excluded"]) == 5
