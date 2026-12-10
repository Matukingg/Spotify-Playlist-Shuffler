"""FastAPI app: thin glue between the Spotify client, the pure core and the browser UI."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import config
from .auth import Auth, NotAuthenticated
from .model import ADDED_BASE, Group, Track, parse_items
from .ordering import MODES, build_order, normalize_options, sequence, stats
from .spotify import Spotify, SpotifyError
from .verify import verify

STATIC = Path(__file__).parent / "static"

auth = Auth(config.CLIENT_ID, config.REDIRECT_URI, config.SCOPES, config.TOKEN_CACHE)
sp = Spotify(auth)
app = FastAPI(title="Album Shuffler")
app.mount("/static", StaticFiles(directory=STATIC), name="static")

STATE: dict[str, dict] = {}        # playlist id -> loaded playlist (meta, tracks, candidates)
LAST_APPLY: dict[str, dict] = {}   # playlist id -> what the last apply wrote (for "retry")
_lock = threading.Lock()           # one write operation at a time
_me: dict = {}


# ---------- plumbing ----------

@app.exception_handler(NotAuthenticated)
def _na(_, exc):
    return JSONResponse({"detail": str(exc), "code": "auth"}, status_code=401)


@app.exception_handler(SpotifyError)
def _se(_, exc: SpotifyError):
    return JSONResponse({"detail": exc.message, "code": "spotify"}, status_code=502 if exc.status >= 500 else exc.status)


@app.exception_handler(ValueError)
def _ve(_, exc):
    return JSONResponse({"detail": str(exc)}, status_code=400)


@app.middleware("http")
async def _loopback_only(request: Request, call_next):
    # Spotify only accepts 127.0.0.1 as redirect host; keep the whole app on it.
    if request.url.hostname == "localhost":
        return RedirectResponse(str(request.url.replace(hostname="127.0.0.1")))
    return await call_next(request)


def me() -> dict:
    global _me
    if not _me:
        _me = sp.me()
    return _me


def fail(status: int, detail: str, code: str = ""):
    raise HTTPException(status, {"detail": detail, "code": code})


@app.exception_handler(HTTPException)
def _he(_, exc: HTTPException):
    d = exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}
    return JSONResponse(d, status_code=exc.status_code)


# ---------- auth ----------

@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/login")
def login():
    if not config.CLIENT_ID:
        fail(400, "SPOTIFY_CLIENT_ID is missing from .env")
    return RedirectResponse(auth.login_url())


@app.get("/callback")
def callback(code: str = "", state: str = "", error: str = ""):
    if error:
        return RedirectResponse(f"/?error={error}")
    auth.exchange(code, state)
    return RedirectResponse("/")


@app.post("/api/logout")
def logout():
    global _me
    auth.logout()
    _me = {}
    STATE.clear()
    return {"ok": True}


@app.get("/api/me")
def api_me():
    if not config.CLIENT_ID:
        return {"configured": False, "authenticated": False}
    if not auth.logged_in:
        return {"configured": True, "authenticated": False}
    try:
        u = me()
    except NotAuthenticated:
        return {"configured": True, "authenticated": False}
    return {"configured": True, "authenticated": True,
            "user": {"id": u.get("id"), "name": u.get("display_name") or u.get("id")}}


# ---------- playlists ----------

def _image(p: dict) -> str:
    imgs = p.get("images") or []
    return imgs[-1]["url"] if imgs else ""


def _editable(p: dict) -> bool:
    return (p.get("owner") or {}).get("id") == me().get("id") or bool(p.get("collaborative"))


def _playlist_summary(p: dict) -> dict:
    items = p.get("items") if isinstance(p.get("items"), dict) else p.get("tracks")
    return {"id": p["id"], "name": p.get("name") or "", "image": _image(p),
            "total": (items or {}).get("total"), "owner": (p.get("owner") or {}).get("display_name")
            or (p.get("owner") or {}).get("id"), "public": bool(p.get("public")),
            "editable": _editable(p), "readable": items is not None,
            "url": (p.get("external_urls") or {}).get("spotify")}


@app.get("/api/playlists")
def playlists():
    return [_playlist_summary(p) for p in sp.my_playlists()]


def load_playlist(pid: str) -> dict:
    meta = sp.playlist(pid)
    try:
        raw = sp.playlist_items(pid)
    except SpotifyError as e:
        if e.status == 403:
            fail(403, "Spotify won't return the tracks of this playlist (only playlists you own "
                      "or collaborate on are guaranteed to be readable).", "forbidden")
        raise
    st = {"meta": _playlist_summary(meta), "snapshot_id": meta.get("snapshot_id"),
          "tracks": parse_items(raw), "candidates": {}, "loaded_at": time.time()}
    st["meta"]["total"] = len(st["tracks"])
    old = STATE.get(pid)
    if old:
        st["candidates"] = old["candidates"]
    STATE[pid] = st
    return st


def state(pid: str) -> dict:
    st = STATE.get(pid)
    if not st:
        st = load_playlist(pid)
    return st


@app.post("/api/playlists/{pid}/load")
def api_load(pid: str):
    st = load_playlist(pid)
    return {**st["meta"], "snapshot_id": st["snapshot_id"], "backups": list_backups(pid)}


def tracks_with_additions(st: dict, opts: dict) -> list[Track]:
    extra = [st["candidates"][u] for u in opts.get("additions") or [] if u in st["candidates"]]
    return st["tracks"] + extra


def compute(st: dict, opts: dict) -> dict:
    return build_order(tracks_with_additions(st, opts), opts)


def _t(t: Track) -> dict:
    d = t.to_dict()
    d["artist"] = t.artist
    return d


@app.post("/api/playlists/{pid}/preview")
def preview(pid: str, options: dict = Body(default={})):
    st = state(pid)
    r = compute(st, options)
    seq = sequence(r)
    by_pos = {t.pos: t for t in st["tracks"]}
    return {
        "playlist": st["meta"], "snapshot_id": st["snapshot_id"],
        "options": r["options"],
        "groups": [g.summary() for g in r["groups"]],
        "warnings": r["warnings"],
        "duplicates": [{**d, "tracks": [_t(by_pos[p]) for p in d["positions"]]} for d in r["duplicates"]],
        "blocks": [{"kind": b["kind"], "group": b["group"], "tracks": [_t(t) for t in b["tracks"]]}
                   for b in r["blocks"]],
        "moved": [_t(t) for t in r["moved"]],
        "excluded": [{"reason": e["reason"], **_t(e["track"])} for e in r["excluded"]],
        "stats": stats(seq, r["groups"]),
        "source_stats": stats([t for t in st["tracks"] if t.writable], r["groups"]),
        "mode_label": MODES[r["options"]["mode"]],
        "present_albums": present_albums(st),
    }


def present_albums(st: dict) -> dict:
    out: dict[str, dict] = {}
    for t in st["tracks"]:
        if t.kind == "track":
            d = out.setdefault(t.album_id, {"count": 0, "total": t.total_tracks})
            d["count"] += 1
    return out


# ---------- adding tracks: candidates (phase 2 + album search) ----------

def album_summary(a: dict) -> dict:
    return {"id": a.get("id"), "name": a.get("name") or "",
            "artist": ((a.get("artists") or [{}])[0]).get("name", ""),
            "artists": [x.get("name", "") for x in a.get("artists") or []],
            "release_date": a.get("release_date") or "", "precision": a.get("release_date_precision") or "day",
            "total_tracks": a.get("total_tracks") or 0, "album_type": a.get("album_type") or "",
            "image": _album_image(a.get("images"))}


def _album_image(images) -> str:
    imgs = sorted((i for i in images or [] if i.get("url")), key=lambda i: i.get("width") or 0)
    return next((i["url"] for i in imgs if (i.get("width") or 0) >= 64), imgs[-1]["url"] if imgs else "")


def candidate(st: dict, raw: dict, meta: dict) -> Track:
    """A track that could be added to the playlist (from GET /albums/{id}/tracks)."""
    uri = raw.get("uri")
    if uri not in st["candidates"]:
        st["candidates"][uri] = Track(
            ADDED_BASE + len(st["candidates"]), uri, "track", name=raw.get("name") or "",
            artists=[a.get("name", "") for a in raw.get("artists") or []],
            album_id=meta["id"], album_name=meta["name"], album_artists=meta["artists"],
            release_date=meta["release_date"], precision=meta["precision"],
            total_tracks=meta["total_tracks"], album_type=meta["album_type"],
            disc=raw.get("disc_number") or 1, number=raw.get("track_number") or 0,
            duration_ms=raw.get("duration_ms") or 0, image=meta["image"])
    return st["candidates"][uri]


@app.get("/api/search")
def search(q: str, offset: int = 0):
    q = q.strip()
    if not q:
        return {"artists": [], "albums": [], "next_offset": None}
    res = sp.search(q, "album,artist" if offset == 0 else "album", offset)
    albums = res.get("albums") or {}
    artists = (res.get("artists") or {}).get("items") or []
    return {
        "artists": [{"id": a["id"], "name": a.get("name"), "image": _album_image(a.get("images"))}
                    for a in artists[:4] if a],
        "albums": [album_summary(a) for a in albums.get("items") or [] if a],
        "next_offset": offset + 10 if albums.get("next") and offset + 10 < 1000 else None,
    }


@app.get("/api/artists/{aid}/albums")
def artist_albums(aid: str, groups: str = "album"):
    allowed = {"album", "single", "compilation", "appears_on"}
    groups = ",".join(g for g in groups.split(",") if g in allowed) or "album"
    albums = [album_summary(a) for a in sp.artist_albums(aid, groups)]
    return sorted(albums, key=lambda a: a["release_date"])


@app.post("/api/playlists/{pid}/albums/{album_id}")
def album_candidates(pid: str, album_id: str):
    """Tracks of an album that aren't in the playlist yet, ready to be sent as `additions`."""
    st = state(pid)
    meta = album_summary(sp.album(album_id))
    present = {t.uri for t in st["tracks"]}
    tracks = [candidate(st, raw, meta) for raw in sp.album_tracks(album_id)
              if raw.get("uri") and raw["uri"] not in present]
    return {"album": meta, "uris": [t.uri for t in tracks], "count": len(tracks)}


# ---------- phase 2: complete albums ----------

@app.post("/api/playlists/{pid}/missing")
def missing(pid: str, options: dict = Body(default={})):
    st = state(pid)
    r = compute(st, {**options, "additions": []})
    present = {t.uri for t in st["tracks"]}
    out = []
    for g in r["groups"]:
        if g.loose or not g.total_tracks or g.count >= g.total_tracks or g.id.startswith(("episode:", "single:")):
            continue
        ref = g.tracks[0]
        meta = {"id": g.id, "name": ref.album_name, "artists": ref.album_artists,
                "release_date": ref.release_date, "precision": ref.precision,
                "total_tracks": ref.total_tracks, "album_type": ref.album_type, "image": ref.image}
        miss = [_t(candidate(st, raw, meta)) for raw in sp.album_tracks(g.id)
                if raw.get("uri") and raw["uri"] not in present]
        if miss:
            out.append({"album": g.summary(), "tracks": miss})
    return out


# ---------- backups ----------

def _backup_path(pid: str, name: str) -> Path:
    p = (config.BACKUP_DIR / Path(name).name).resolve()
    if p.parent != config.BACKUP_DIR.resolve() or not p.name.startswith(pid + "_") or not p.exists():
        fail(404, "Backup not found")
    return p


def save_backup(pid: str, st: dict, note: str = "") -> str:
    config.BACKUP_DIR.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = config.BACKUP_DIR / f"{pid}_{ts}.json"
    n = 1
    while path.exists():
        path = config.BACKUP_DIR / f"{pid}_{ts}-{n}.json"
        n += 1
    path.write_text(json.dumps({
        "playlist_id": pid, "name": st["meta"]["name"], "snapshot_id": st["snapshot_id"],
        "created_at": datetime.now().isoformat(timespec="seconds"), "note": note,
        "uris": [t.uri for t in st["tracks"]],
        "tracks": [{"uri": t.uri, "name": t.name, "artist": t.artist, "album": t.album_name}
                   for t in st["tracks"]],
    }, ensure_ascii=False, indent=1))
    return path.name


def list_backups(pid: str) -> list[dict]:
    if not config.BACKUP_DIR.exists():
        return []
    out = []
    for p in sorted(config.BACKUP_DIR.glob(f"{pid}_*.json"), reverse=True):
        try:
            d = json.loads(p.read_text())
        except ValueError:
            continue
        out.append({"file": p.name, "created_at": d.get("created_at"), "count": len(d.get("uris", [])),
                    "name": d.get("name"), "note": d.get("note", "")})
    return out


@app.get("/api/playlists/{pid}/backups")
def backups(pid: str):
    return list_backups(pid)


# ---------- write + verify ----------

def write_and_verify(target_id: str, uris: list[str], albums=None, opts=None, album_order=None) -> list[dict]:
    sp.replace_items(target_id, uris)
    actual = parse_items(sp.playlist_items(target_id))
    if [t.uri for t in actual] != uris:   # give Spotify a moment, then read once more
        time.sleep(2)
        actual = parse_items(sp.playlist_items(target_id))
    return verify(uris, actual, albums, opts, album_order)


def _target(pid_or_new: dict, uris: list[str], checks: list[dict]) -> dict:
    return {**pid_or_new, "count": len(uris), "checks": checks, "ok": all(c["ok"] for c in checks)}


@app.post("/api/playlists/{pid}/apply")
def apply(pid: str, body: dict = Body(...)):
    opts = normalize_options(body.get("options"))
    target = body.get("target", "new")
    with _lock:
        st = state(pid)
        if body.get("snapshot_id") and body["snapshot_id"] != st["snapshot_id"]:
            fail(409, "The analysis is out of date; it has been reloaded.", "changed")
        r = compute(st, opts)
        seq = [t.uri for t in sequence(r)]
        moved = [t.uri for t in r["moved"]]
        locals_ = [t for t in st["tracks"] if t.kind == "local"]
        name = st["meta"]["name"]

        if target == "overwrite":
            if not st["meta"]["editable"]:
                fail(403, "You can't overwrite a playlist you don't own; create a new one instead.")
            if locals_ and not body.get("confirm_local_loss"):
                fail(400, f"This playlist has {len(locals_)} local file(s) that the API can't re-add: "
                          "they will be lost. Confirm to continue.", "confirm_local")
            if opts["loose_mode"] == "exclude" and not body.get("confirm_exclude"):
                fail(400, "Excluding loose tracks while overwriting removes them from this playlist. "
                          "Confirm to continue.", "confirm_exclude")
            current = sp.playlist(pid).get("snapshot_id")
            if current != st["snapshot_id"]:
                load_playlist(pid)
                fail(409, "The playlist changed in Spotify since the analysis; it has been reloaded. "
                          "Check the preview and apply again.", "changed")
            if not seq:
                fail(400, "The result would be empty; refusing to overwrite.")
            backup = save_backup(pid, st, "before overwrite")
            main = {"id": pid, "name": name, "url": st["meta"].get("url"), "created": False}
        else:
            backup = None
            created = sp.create_playlist(f"{name} · {MODES[opts['mode']]}", st["meta"]["public"],
                                         f"Album-shuffled copy of “{name}”.")
            main = {"id": created["id"], "name": created.get("name"), "created": True,
                    "url": (created.get("external_urls") or {}).get("spotify")}

        albums = {g.id: g for g in r["groups"] if not g.loose}
        record = {"targets": [{"id": main["id"], "uris": seq, "albums": albums, "opts": opts,
                               "album_order": r["album_order"], "info": main}], "backup": backup}
        LAST_APPLY[pid] = record
        results = [_target(main, seq, write_and_verify(main["id"], seq, albums, opts, r["album_order"]))]

        if moved:
            created = sp.create_playlist(f"{name} · loose", st["meta"]["public"],
                                         f"Loose tracks moved out of “{name}”.")
            info = {"id": created["id"], "name": created.get("name"), "created": True,
                    "url": (created.get("external_urls") or {}).get("spotify")}
            record["targets"].append({"id": info["id"], "uris": moved, "albums": None, "opts": None,
                                      "album_order": None, "info": info})
            results.append(_target(info, moved, write_and_verify(info["id"], moved)))

        if target == "overwrite":
            load_playlist(pid)
        return {"targets": results, "backup": backup, "excluded": len(r["excluded"]),
                "ok": all(t["ok"] for t in results)}


@app.post("/api/playlists/{pid}/retry")
def retry(pid: str):
    rec = LAST_APPLY.get(pid)
    if not rec:
        fail(404, "Nothing to retry.")
    with _lock:
        results = [_target(t["info"], t["uris"],
                           write_and_verify(t["id"], t["uris"], t["albums"], t["opts"], t["album_order"]))
                   for t in rec["targets"]]
        if any(t["id"] == pid for t in rec["targets"]):
            load_playlist(pid)
    return {"targets": results, "backup": rec["backup"], "ok": all(t["ok"] for t in results)}


@app.post("/api/playlists/{pid}/restore")
def restore(pid: str, body: dict = Body(...)):
    path = _backup_path(pid, body.get("file", ""))
    data = json.loads(path.read_text())
    uris = [u for u in data["uris"] if u and not u.startswith("spotify:local:")]
    skipped = sum(1 for u in data["uris"] if u and u.startswith("spotify:local:"))
    with _lock:
        st = load_playlist(pid)
        if not st["meta"]["editable"]:
            fail(403, "You can't modify a playlist you don't own.")
        safety = save_backup(pid, st, f"before restoring {path.name}")
        info = {"id": pid, "name": st["meta"]["name"], "url": st["meta"].get("url"), "created": False}
        results = [_target(info, uris, write_and_verify(pid, uris))]
        load_playlist(pid)
    return {"targets": results, "backup": safety, "skipped_local": skipped,
            "ok": all(t["ok"] for t in results)}
