"""Pure ordering logic: takes parsed tracks + options, returns the new playlist layout."""
from __future__ import annotations

import random
from collections import Counter

from .model import (Group, Track, artist_key, build_groups, classify, date_key,
                    find_duplicates, find_warnings, fold)

MODES = {
    "random": "shuffled",
    "date": "by date",
    "artist": "by artist",
    "album_name": "by album",
    "added": "by date added",
    "duration": "by length",
    "reverse": "reversed",
    "original": "albums grouped",
    "fix_internal": "fixed",
}
LOOSE_MODES = ("end", "start", "interleave", "units", "with_artist", "move", "exclude")

DEFAULTS = {
    "mode": "random", "seed": 1, "avoid_same_artist": False, "direction": "asc",
    "loose_mode": "end", "loose_order": "original", "interleave_k": 1,
    "min_tracks": 3, "min_pct": 50, "overrides": {}, "dedupe": False, "remove_positions": [],
    "remove_albums": [],
}


def normalize_options(opts: dict | None) -> dict:
    o = {**DEFAULTS, **(opts or {})}
    if o["mode"] not in MODES:
        raise ValueError(f"unknown mode {o['mode']!r}")
    if o["loose_mode"] not in LOOSE_MODES:
        raise ValueError(f"unknown loose_mode {o['loose_mode']!r}")
    o["interleave_k"] = max(1, int(o["interleave_k"]))
    o["min_tracks"] = max(1, int(o["min_tracks"]))
    o["min_pct"] = float(o["min_pct"])
    return o


# ---------- album (unit) ordering ----------

def sort_spec(mode: str, direction: str):
    """(key function, reverse) for deterministic modes."""
    s = -1 if direction == "desc" else 1
    tie = lambda u: (artist_key(u.artist), fold(u.name))  # noqa: E731
    if mode == "date":
        return (lambda u: (s * date_key(u.release_date), *tie(u))), False
    if mode == "artist":
        return (lambda u: (artist_key(u.artist), s * date_key(u.release_date), fold(u.name))), False
    if mode == "duration":
        return (lambda u: (s * u.duration_ms, *tie(u))), False
    if mode == "album_name":
        return (lambda u: (fold(u.name), artist_key(u.artist))), direction == "desc"
    if mode == "added":
        return (lambda u: (u.added_at, u.first_pos)), direction == "desc"
    if mode == "reverse":
        return (lambda u: u.first_pos), True
    return (lambda u: u.first_pos), False   # original / fix_internal


def _feasible_after(counts: Counter, artist: str, remaining: int) -> bool:
    """After placing `artist`, can the `remaining` items be arranged with no two adjacent
    equal artists and the next one different from `artist`?"""
    for b, c in counts.most_common(3):
        c = c - 1 if b == artist else c
        limit = remaining // 2 if b == artist else (remaining + 1) // 2
        if c > limit:
            return False
    return counts[artist] - 1 <= remaining // 2


def shuffle_units(units: list[Group], rng: random.Random, avoid_same_artist: bool) -> list[Group]:
    items = units[:]
    rng.shuffle(items)
    if not avoid_same_artist:
        return items
    counts = Counter(artist_key(u.artist) for u in items)
    out, prev = [], None
    while items:
        remaining = len(items) - 1
        pick, tried = None, {}
        for i, u in enumerate(items):
            a = artist_key(u.artist)
            if a == prev:
                continue
            if a not in tried:
                tried[a] = _feasible_after(counts, a, remaining)
            if tried[a]:
                pick = i
                break
        if pick is None:  # impossible to fully avoid: best effort
            pick = next((i for i, u in enumerate(items) if artist_key(u.artist) != prev), 0)
        u = items.pop(pick)
        prev = artist_key(u.artist)
        counts[prev] -= 1
        out.append(u)
    return out


def sort_units(units: list[Group], opts: dict) -> list[Group]:
    if opts["mode"] == "random":
        return shuffle_units(units, random.Random(f"{opts['seed']}-units"), opts["avoid_same_artist"])
    key, rev = sort_spec(opts["mode"], opts["direction"])
    return sorted(units, key=key, reverse=rev)


def is_ordered(units: list[Group], opts: dict, expected_ids: list[str]) -> bool:
    """Do these units (in actual order) respect the chosen mode?"""
    if opts["mode"] == "random":
        return [u.id for u in units] == expected_ids
    key, rev = sort_spec(opts["mode"], opts["direction"])
    ks = [key(u) for u in units]
    return all((b <= a) if rev else (a <= b) for a, b in zip(ks, ks[1:]))


# ---------- loose tracks ----------

def order_loose(tracks: list[Track], how: str, seed) -> list[Track]:
    if how == "random":
        ts = sorted(tracks, key=lambda t: t.pos)
        random.Random(f"{seed}-loose").shuffle(ts)
        return ts
    if how == "artist":
        return sorted(tracks, key=lambda t: (artist_key(t.artist), date_key(t.release_date),
                                             fold(t.album_name), t.disc, t.number, t.pos))
    return sorted(tracks, key=lambda t: t.pos)


def unit_from_track(t: Track) -> Group:
    return Group(id=f"t:{t.pos}", name=t.album_name or t.name, artist=t.artist, artists=t.artists,
                 release_date=t.release_date, precision=t.precision, total_tracks=t.total_tracks,
                 album_type=t.album_type, image=t.image, tracks=[t], loose=True)


# ---------- main entry point ----------

def album_block(g: Group) -> dict:
    return {"kind": "album", "group": g.id, "tracks": g.tracks}


def loose_block(ts: list[Track]) -> dict:
    return {"kind": "loose", "group": None, "tracks": ts}


def build_order(tracks: list[Track], opts: dict | None = None) -> dict:
    """Compute analysis + new order.

    Returns dict with: groups, duplicates, warnings, blocks (main playlist, list of
    {kind, group, tracks}), moved (tracks for the 'loose' playlist), excluded
    ([{track, reason}]), album_order (album ids in order), options.
    """
    o = normalize_options(opts)
    duplicates = find_duplicates(tracks)
    remove = set(o["remove_positions"]) if o["dedupe"] else set()
    drop_albums = set(o["remove_albums"])
    excluded = [{"track": t, "reason": t.kind} for t in tracks if not t.writable]
    excluded += [{"track": t, "reason": "duplicate"} for t in tracks if t.writable and t.pos in remove]
    excluded += [{"track": t, "reason": "album removed"} for t in tracks
                 if t.writable and t.pos not in remove and t.album_id in drop_albums]
    kept = [t for t in tracks if t.writable and t.pos not in remove and t.album_id not in drop_albums]

    groups = build_groups(kept)
    classify(groups, o["min_tracks"], o["min_pct"], o["overrides"])
    warnings = find_warnings(tracks, build_groups(tracks))
    albums = [g for g in groups if not g.loose]
    loose = [t for g in groups if g.loose for t in g.tracks]
    moved: list[Track] = []
    blocks: list[dict] = []

    if o["mode"] == "fix_internal":
        # keep everything where it is, but each album becomes one block, in internal order
        album_of = {t.pos: g for g in albums for t in g.tracks}
        emitted = set()
        for t in sorted(kept, key=lambda t: t.pos):
            g = album_of.get(t.pos)
            if g is None:
                blocks.append(loose_block([t]))
            elif g.id not in emitted:
                emitted.add(g.id)
                blocks.append(album_block(g))
    elif o["loose_mode"] == "units":
        units = sort_units(albums + [unit_from_track(t) for t in loose], o)
        blocks = [loose_block(u.tracks) if u.loose else album_block(u) for u in units]
    else:
        ordered = sort_units(albums, o)
        lo = order_loose(loose, o["loose_order"], o["seed"])
        lm = o["loose_mode"]
        if lm == "start":
            blocks = ([loose_block(lo)] if lo else []) + [album_block(g) for g in ordered]
        elif lm == "end":
            blocks = [album_block(g) for g in ordered] + ([loose_block(lo)] if lo else [])
        elif lm == "interleave":
            k, queue = o["interleave_k"], list(lo)
            for i, g in enumerate(ordered):
                blocks.append(album_block(g))
                if queue and i < len(ordered) - 1:
                    blocks.append(loose_block(queue[:k]))
                    queue = queue[k:]
            if queue:
                blocks.append(loose_block(queue))
        elif lm == "with_artist":
            last_idx = {}
            for i, g in enumerate(ordered):
                for a in g.artists or [g.artist]:
                    last_idx[artist_key(a)] = i
            attached: dict[int, list[Track]] = {}
            rest = []
            for t in lo:
                idx = next((last_idx[artist_key(a)] for a in t.artists if artist_key(a) in last_idx), None)
                (attached.setdefault(idx, []) if idx is not None else rest).append(t)
            for i, g in enumerate(ordered):
                blocks.append(album_block(g))
                if i in attached:
                    blocks.append(loose_block(attached[i]))
            if rest:
                blocks.append(loose_block(rest))
        elif lm == "move":
            blocks = [album_block(g) for g in ordered]
            moved = lo
        elif lm == "exclude":
            blocks = [album_block(g) for g in ordered]
            excluded += [{"track": t, "reason": "loose excluded"} for t in lo]

    return {
        "options": o,
        "groups": groups,
        "duplicates": duplicates,
        "warnings": warnings,
        "blocks": blocks,
        "moved": moved,
        "excluded": excluded,
        "album_order": [b["group"] for b in blocks if b["kind"] == "album"],
    }


def sequence(result: dict) -> list[Track]:
    return [t for b in result["blocks"] for t in b["tracks"]]


def stats(tracks: list[Track], groups: list[Group]) -> dict:
    albums = [g for g in groups if not g.loose]
    ids = {t.pos for t in tracks}
    years = [date_key(t.release_date) // 10000 for t in tracks if date_key(t.release_date)]
    per_artist = Counter(g.artist for g in albums if any(t.pos in ids for t in g.tracks))
    return {
        "tracks": len(tracks),
        "duration_ms": sum(t.duration_ms for t in tracks),
        "albums": sum(1 for g in albums if any(t.pos in ids for t in g.tracks)),
        "loose": sum(1 for g in groups if g.loose for t in g.tracks if t.pos in ids),
        "artists": len({t.artist for t in tracks}),
        "top_artists": per_artist.most_common(10),
        "year_min": min(years, default=None),
        "year_max": max(years, default=None),
    }
