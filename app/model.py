"""Pure data model: parse playlist items, group them into albums, classify loose tracks.

No I/O here. Everything takes plain Python data and returns plain Python data.
"""
from __future__ import annotations

import unicodedata
from collections import defaultdict
from dataclasses import asdict, dataclass, field


@dataclass
class Track:
    pos: int                      # index in the original playlist (additions get pos >= ADDED_BASE)
    uri: str
    kind: str                     # track | episode | local | unavailable
    name: str = ""
    artists: list[str] = field(default_factory=list)
    album_id: str = ""
    album_name: str = ""
    album_artists: list[str] = field(default_factory=list)
    release_date: str = ""
    precision: str = "day"
    total_tracks: int = 0
    album_type: str = ""
    disc: int = 1
    number: int = 0
    duration_ms: int = 0
    added_at: str = ""
    image: str = ""

    @property
    def writable(self) -> bool:
        return self.kind in ("track", "episode") and self.uri.startswith("spotify:")

    @property
    def artist(self) -> str:
        return self.artists[0] if self.artists else ""

    def to_dict(self) -> dict:
        return asdict(self)


ADDED_BASE = 1_000_000


@dataclass
class Group:
    """A set of tracks that share an album (or a single loose track used as a unit)."""
    id: str
    name: str
    artist: str
    artists: list[str]
    release_date: str
    precision: str
    total_tracks: int
    album_type: str
    image: str
    tracks: list[Track] = field(default_factory=list)
    loose: bool = False
    reason: str = ""
    overridden: bool = False

    @property
    def count(self) -> int:
        return len(self.tracks)

    @property
    def first_pos(self) -> int:
        return min(t.pos for t in self.tracks)

    @property
    def added_at(self) -> str:
        return min((t.added_at for t in self.tracks if t.added_at), default="")

    @property
    def duration_ms(self) -> int:
        return sum(t.duration_ms for t in self.tracks)

    def summary(self) -> dict:
        return {
            "id": self.id, "name": self.name, "artist": self.artist, "artists": self.artists,
            "release_date": self.release_date, "precision": self.precision,
            "total_tracks": self.total_tracks, "album_type": self.album_type, "image": self.image,
            "count": self.count, "loose": self.loose, "reason": self.reason,
            "overridden": self.overridden, "duration_ms": self.duration_ms,
        }


# ---------- text / date helpers ----------

def fold(s: str) -> str:
    """Case- and accent-insensitive form."""
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).casefold().strip()


def artist_key(s: str) -> str:
    """Artist sort key: accent/case-insensitive, ignoring a leading 'The '."""
    s = fold(s)
    return s[4:] if s.startswith("the ") else s


def date_key(release_date: str) -> int:
    """'1999' -> 19990101, '1999-05' -> 19990501: incomplete dates sort at the start of their period."""
    parts = (release_date or "").split("-")
    try:
        y = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 1
        d = int(parts[2]) if len(parts) > 2 else 1
    except ValueError:
        return 0
    return y * 10000 + m * 100 + d


# ---------- parsing ----------

def _image(images) -> str:
    if not images:
        return ""
    # smallest image >= 64px if available, else the last one
    sized = sorted((i for i in images if i.get("url")), key=lambda i: i.get("width") or 0)
    for i in sized:
        if (i.get("width") or 0) >= 64:
            return i["url"]
    return sized[-1]["url"] if sized else ""


def parse_items(raw_items: list[dict], start_pos: int = 0) -> list[Track]:
    """Turn raw API playlist items into Tracks. Accepts both `item` (2026) and legacy `track` keys."""
    out: list[Track] = []
    for i, it in enumerate(raw_items, start=start_pos):
        obj = it.get("item") if "item" in it else it.get("track")
        added = it.get("added_at") or ""
        if not obj:
            out.append(Track(i, "", "unavailable", added_at=added))
            continue
        uri = obj.get("uri") or ""
        if obj.get("is_local") or it.get("is_local") or uri.startswith("spotify:local:"):
            out.append(Track(i, uri, "local", name=obj.get("name") or "",
                             artists=[a.get("name", "") for a in obj.get("artists") or []],
                             album_name=(obj.get("album") or {}).get("name") or "",
                             duration_ms=obj.get("duration_ms") or 0, added_at=added))
            continue
        if obj.get("type") == "episode":
            show = obj.get("show") or {}
            out.append(Track(
                i, uri, "episode", name=obj.get("name") or "",
                artists=[show.get("name") or "Podcast"], album_id="episode:" + uri,
                album_name=show.get("name") or "", album_artists=[show.get("name") or ""],
                release_date=obj.get("release_date") or "",
                precision=obj.get("release_date_precision") or "day", total_tracks=1,
                album_type="episode", duration_ms=obj.get("duration_ms") or 0, added_at=added,
                image=_image(obj.get("images") or show.get("images"))))
            continue
        alb = obj.get("album") or {}
        out.append(Track(
            i, uri, "track", name=obj.get("name") or "",
            artists=[a.get("name", "") for a in obj.get("artists") or []],
            album_id=alb.get("id") or ("single:" + uri),
            album_name=alb.get("name") or "",
            album_artists=[a.get("name", "") for a in alb.get("artists") or []],
            release_date=alb.get("release_date") or "",
            precision=alb.get("release_date_precision") or "day",
            total_tracks=alb.get("total_tracks") or 0,
            album_type=alb.get("album_type") or "",
            disc=obj.get("disc_number") or 1, number=obj.get("track_number") or 0,
            duration_ms=obj.get("duration_ms") or 0, added_at=added,
            image=_image(alb.get("images"))))
    return out


# ---------- grouping & classification ----------

def build_groups(tracks: list[Track]) -> list[Group]:
    """Group writable tracks by album, in order of first appearance; tracks sorted by (disc, number)."""
    groups: dict[str, Group] = {}
    for t in tracks:
        if not t.writable:
            continue
        g = groups.get(t.album_id)
        if g is None:
            g = groups[t.album_id] = Group(
                id=t.album_id, name=t.album_name, artist=(t.album_artists or t.artists or [""])[0],
                artists=t.album_artists or t.artists, release_date=t.release_date,
                precision=t.precision, total_tracks=t.total_tracks, album_type=t.album_type,
                image=t.image)
        g.tracks.append(t)
    for g in groups.values():
        g.tracks.sort(key=lambda t: (t.disc, t.number, t.pos))
    return sorted(groups.values(), key=lambda g: g.first_pos)


def classify(groups: list[Group], min_tracks: int = 3, min_pct: float = 50,
             overrides: dict[str, str] | None = None) -> None:
    """Mark each group as album or loose (in place). overrides: {album_id: 'album'|'loose'}."""
    overrides = overrides or {}
    for g in groups:
        if g.album_type == "episode":
            g.loose, g.reason = True, "podcast episode"
        elif g.album_type == "single":
            g.loose, g.reason = True, "album_type is single"
        elif g.count < min_tracks:
            g.loose, g.reason = True, f"{g.count} track(s) < {min_tracks}"
        elif g.total_tracks and g.count * 100 < min_pct * g.total_tracks:
            g.loose, g.reason = True, f"{g.count}/{g.total_tracks} is under {min_pct:g}%"
        else:
            g.loose, g.reason = False, f"{g.count}/{g.total_tracks or '?'} tracks"
        g.overridden = False
        if g.id in overrides and g.album_type != "episode":
            want_loose = overrides[g.id] == "loose"
            if want_loose != g.loose:
                g.loose, g.overridden = want_loose, True
                g.reason = "marked manually"


# ---------- warnings & duplicates ----------

def find_duplicates(tracks: list[Track]) -> list[dict]:
    """Groups of duplicate positions. kind 'uri' = same URI; 'fuzzy' = same name + artist, duration ±2 s."""
    out = []
    by_uri: dict[str, list[Track]] = defaultdict(list)
    for t in tracks:
        if t.writable:
            by_uri[t.uri].append(t)
    for ts in by_uri.values():
        if len(ts) > 1:
            out.append({"kind": "uri", "positions": [t.pos for t in ts]})
    firsts = [ts[0] for ts in by_uri.values()]
    buckets: dict[tuple, list[Track]] = defaultdict(list)
    for t in firsts:
        if t.kind == "track":
            buckets[(fold(t.name), fold(t.artist))].append(t)
    for ts in buckets.values():
        if len(ts) < 2:
            continue
        ts.sort(key=lambda t: t.duration_ms)
        cluster = [ts[0]]
        for t in ts[1:]:
            if t.duration_ms - cluster[0].duration_ms <= 2000:
                cluster.append(t)
            else:
                if len(cluster) > 1:
                    out.append({"kind": "fuzzy", "positions": sorted(c.pos for c in cluster)})
                cluster = [t]
        if len(cluster) > 1:
            out.append({"kind": "fuzzy", "positions": sorted(c.pos for c in cluster)})
    out.sort(key=lambda d: d["positions"][0])
    return out


def find_warnings(tracks: list[Track], groups: list[Group]) -> list[dict]:
    w = []
    for g in groups:
        orig = [t for t in g.tracks if t.pos < ADDED_BASE]
        if len(orig) < 2:
            continue
        by_pos = sorted(orig, key=lambda t: t.pos)
        if [(t.disc, t.number) for t in by_pos] != sorted((t.disc, t.number) for t in by_pos):
            w.append({"type": "unordered", "album_id": g.id,
                      "message": f"“{g.name}” — tracks are out of order"})
        # contiguous = its tracks occupy consecutive positions (ignoring nothing else)
        ps = [t.pos for t in by_pos]
        if ps[-1] - ps[0] + 1 != len(ps):
            blocks = 1 + sum(1 for a, b in zip(ps, ps[1:]) if b != a + 1)
            w.append({"type": "split", "album_id": g.id,
                      "message": f"“{g.name}” — split into {blocks} non-contiguous blocks"})
    locals_ = [t for t in tracks if t.kind == "local"]
    if locals_:
        w.append({"type": "local", "positions": [t.pos for t in locals_],
                  "message": f"{len(locals_)} local file(s): the API can't re-add them, "
                             "so they won't be in the result"})
    unavailable = [t for t in tracks if t.kind == "unavailable"]
    if unavailable:
        w.append({"type": "unavailable", "positions": [t.pos for t in unavailable],
                  "message": f"{len(unavailable)} unavailable item(s) (null in the API): "
                             "they won't be in the result"})
    episodes = [t for t in tracks if t.kind == "episode"]
    if episodes:
        w.append({"type": "episode", "positions": [t.pos for t in episodes],
                  "message": f"{len(episodes)} podcast episode(s): kept, treated as loose tracks"})
    return w
