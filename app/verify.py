"""Pure post-write verification: compare what Spotify returns against what we expected."""
from __future__ import annotations

import difflib
from collections import defaultdict

from .model import Group, Track
from .ordering import is_ordered


def _check(name: str, ok: bool, detail: str = "") -> dict:
    return {"name": name, "ok": bool(ok), "detail": detail}


def sequence_diff(expected: list[str], actual: list[str], limit: int = 10) -> str:
    lines = []
    sm = difflib.SequenceMatcher(a=expected, b=actual, autojunk=False)
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        lines.append(f"{op} expected[{i1}:{i2}] {expected[i1:i2][:3]} -> actual[{j1}:{j2}] {actual[j1:j2][:3]}")
        if len(lines) >= limit:
            lines.append("…")
            break
    return "\n".join(lines)


def verify(expected_uris: list[str], actual: list[Track], albums: dict[str, Group] | None = None,
           opts: dict | None = None, expected_album_order: list[str] | None = None) -> list[dict]:
    """Run the checks. `albums` = album-classified groups by id (omit for a sequence-only check,
    e.g. after a restore or for the loose-tracks playlist)."""
    actual_uris = [t.uri for t in actual]
    checks = []
    same = actual_uris == expected_uris
    checks.append(_check("Track sequence matches exactly", same,
                         "" if same else sequence_diff(expected_uris, actual_uris)))

    if albums is not None:
        positions: dict[str, list[int]] = defaultdict(list)
        for i, t in enumerate(actual):
            if t.album_id in albums:
                positions[t.album_id].append(i)

        broken = [albums[a].name for a, ps in positions.items() if ps[-1] - ps[0] + 1 != len(ps)]
        checks.append(_check("Each album is one contiguous block", not broken,
                             "Split: " + ", ".join(broken[:10]) if broken else ""))

        bad = []
        for a, ps in positions.items():
            ts = [actual[i] for i in ps]
            # strictly increasing; an exact duplicate the user chose to keep may repeat its number
            if any((y.disc, y.number) < (x.disc, x.number)
                   or ((y.disc, y.number) == (x.disc, x.number) and x.uri != y.uri)
                   for x, y in zip(ts, ts[1:])):
                bad.append(albums[a].name)
        checks.append(_check("Disc/track numbers strictly increase inside each album", not bad,
                             "Out of order: " + ", ".join(bad[:10]) if bad else ""))

        if opts is not None:
            order = sorted(positions, key=lambda a: positions[a][0])
            ok = is_ordered([albums[a] for a in order], opts, expected_album_order or [])
            checks.append(_check("Album order matches the chosen mode", ok,
                                 "" if ok else "Album order: " + " → ".join(albums[a].name for a in order[:8])))

    checks.append(_check("Track count is as expected", len(actual) == len(expected_uris),
                         f"expected {len(expected_uris)}, got {len(actual)}"))
    return checks
