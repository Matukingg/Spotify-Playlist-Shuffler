import json
import random
from pathlib import Path

import pytest

from app.model import Group, Track, artist_key, build_groups, classify, date_key, parse_items
from app.ordering import build_order, sequence, shuffle_units, stats

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def tracks():
    return parse_items(json.loads((FIX / "mixed.json").read_text())["items"])


def names(ts):
    return [t.name for t in ts]


def album_ids(result):
    return result["album_order"]


# ---------- parsing ----------

def test_parse_kinds(tracks):
    kinds = [t.kind for t in tracks]
    assert kinds.count("local") == 1
    assert kinds.count("episode") == 1
    assert kinds.count("unavailable") == 1
    assert len(tracks) == 26


def test_parse_accepts_legacy_track_key():
    raw = [{"added_at": "", "track": {"type": "track", "uri": "spotify:track:x", "name": "X",
                                       "artists": [{"name": "Y"}], "album": {"id": "Q", "name": "Q"},
                                       "disc_number": 1, "track_number": 1}}]
    (t,) = parse_items(raw)
    assert t.kind == "track" and t.album_id == "Q"


# ---------- grouping ----------

def test_split_unordered_album_is_merged_and_sorted(tracks):
    groups = {g.id: g for g in build_groups(tracks)}
    assert names(groups["A"].tracks) == ["A1", "A2", "A3", "A4", "A5"]


def test_multi_disc_order(tracks):
    groups = {g.id: g for g in build_groups(tracks)}
    assert names(groups["B"].tracks) == ["B1-1", "B1-2", "B1-3", "B2-1", "B2-2"]


def test_classification(tracks):
    groups = build_groups(tracks)
    classify(groups, 3, 50)
    loose = {g.id for g in groups if g.loose}
    assert loose == {"S", "D", "K", "episode:spotify:episode:ep1"}
    classify(groups, 3, 50, {"D": "album", "C": "loose"})
    loose = {g.id for g in groups if g.loose}
    assert "D" not in loose and "C" in loose


def test_warnings(tracks):
    r = build_order(tracks, {"mode": "original"})
    types = {(w["type"], w.get("album_id")) for w in r["warnings"]}
    assert ("unordered", "A") in types
    assert ("split", "A") in types
    assert ("split", "C") in types        # the duplicate c2 far away
    assert ("unordered", "B") in types
    assert {"local", "episode", "unavailable"} <= {t for t, _ in types}


def test_duplicates(tracks):
    r = build_order(tracks)
    dups = {(d["kind"], tuple(d["positions"])) for d in r["duplicates"]}
    assert ("uri", (4, 24)) in dups
    assert ("fuzzy", (20, 25)) in dups


def test_dedupe_removes_selected(tracks):
    r = build_order(tracks, {"mode": "original", "dedupe": True, "remove_positions": [24, 25]})
    uris = [t.uri for t in sequence(r)]
    assert uris.count("spotify:track:c2") == 1
    assert "spotify:track:k1b" not in uris


# ---------- dates & artists ----------

def test_date_key_precision():
    assert date_key("1999") == 19990101
    assert date_key("1999-03") == 19990301
    assert date_key("1999-03-15") == 19990315
    assert date_key("1999") < date_key("1999-03") < date_key("1999-03-15")
    assert date_key("") == 0


def test_artist_key():
    assert artist_key("The Zebras") == artist_key("the zebras") == "zebras"
    assert artist_key("Árbol") == "arbol"
    assert artist_key("Ñandú") == "nandu"
    assert artist_key("Theodore") == "theodore"


def test_mode_date(tracks):
    assert album_ids(build_order(tracks, {"mode": "date"})) == ["E", "B", "C", "A"]
    assert album_ids(build_order(tracks, {"mode": "date", "direction": "desc"})) == ["A", "C", "B", "E"]


def test_date_ties_broken_by_artist_then_name():
    def g(id, artist, name):
        return Group(id, name, artist, [artist], "2000", "year", 3, "album", "",
                     [Track(len(id), f"spotify:track:{id}", "track")])
    from app.ordering import sort_units, normalize_options
    units = [g("1", "Zed", "B"), g("2", "Abe", "Z"), g("3", "Zed", "A")]
    out = sort_units(units, normalize_options({"mode": "date"}))
    assert [u.id for u in out] == ["2", "3", "1"]


def test_mode_artist(tracks):
    assert album_ids(build_order(tracks, {"mode": "artist"})) == ["C", "B", "E", "A"]
    assert album_ids(build_order(tracks, {"mode": "artist", "direction": "desc"})) == ["C", "B", "A", "E"]


def test_mode_reverse_and_original(tracks):
    assert album_ids(build_order(tracks, {"mode": "original"})) == ["A", "C", "B", "E"]
    assert album_ids(build_order(tracks, {"mode": "reverse"})) == ["E", "B", "C", "A"]


def test_mode_album_name_and_duration(tracks):
    assert album_ids(build_order(tracks, {"mode": "album_name"})) == ["C", "B", "E", "A"]
    r = build_order(tracks, {"mode": "duration", "direction": "desc"})
    assert album_ids(r)[0] == "C"   # 5 tracks incl. duplicate


def test_fix_internal_keeps_loose_in_place(tracks):
    r = build_order(tracks, {"mode": "fix_internal"})
    seq = names(sequence(r))
    assert seq[:5] == ["A1", "A2", "A3", "A4", "A5"]
    assert seq[5:10] == ["C1", "C2", "C2", "C3", "C4"]
    assert seq.index("Single Song") < seq.index("D1") < seq.index("E1")


# ---------- shuffle ----------

def test_shuffle_is_deterministic(tracks):
    a = album_ids(build_order(tracks, {"mode": "random", "seed": 42}))
    b = album_ids(build_order(tracks, {"mode": "random", "seed": 42}))
    assert a == b
    seen = {tuple(album_ids(build_order(tracks, {"mode": "random", "seed": s}))) for s in range(20)}
    assert len(seen) > 1


def test_changing_loose_options_keeps_album_shuffle(tracks):
    a = album_ids(build_order(tracks, {"seed": 7, "loose_mode": "end"}))
    b = album_ids(build_order(tracks, {"seed": 7, "loose_mode": "interleave", "loose_order": "random"}))
    assert a == b


def _units(artists):
    return [Group(str(i), f"al{i}", a, [a], "2000", "year", 3, "album", "",
                  [Track(i, f"spotify:track:{i}", "track")]) for i, a in enumerate(artists)]


@pytest.mark.parametrize("seed", range(30))
def test_avoid_same_artist(seed):
    artists = ["x"] * 5 + ["y"] * 4 + ["z"] * 2
    out = shuffle_units(_units(artists), random.Random(seed), True)
    assert len(out) == 11
    assert all(a.artist != b.artist for a, b in zip(out, out[1:]))


def test_avoid_same_artist_best_effort_when_impossible():
    out = shuffle_units(_units(["x"] * 5 + ["y"]), random.Random(1), True)
    assert len(out) == 6
    adj = sum(a.artist == b.artist for a, b in zip(out, out[1:]))
    assert adj == 3   # minimum possible: x y x x x x -> best is x y x + 3 pairs


# ---------- loose-track handling (5.2) ----------

LOOSE = {"Single Song", "D1", "D2", "Kappa Song", "Ep 1"}


def kinds(r):
    return [b["kind"] for b in r["blocks"]]


def test_loose_end_and_start(tracks):
    r = build_order(tracks, {"mode": "date", "loose_mode": "end"})
    assert kinds(r) == ["album"] * 4 + ["loose"]
    assert set(names(r["blocks"][-1]["tracks"])) == LOOSE
    r = build_order(tracks, {"mode": "date", "loose_mode": "start", "loose_order": "artist"})
    assert kinds(r) == ["loose"] + ["album"] * 4
    first = names(r["blocks"][0]["tracks"])
    assert first[0] == "Single Song"       # Árbol first alphabetically


def test_loose_interleave(tracks):
    r = build_order(tracks, {"mode": "date", "loose_mode": "interleave", "interleave_k": 1})
    assert kinds(r) == ["album", "loose", "album", "loose", "album", "loose", "album", "loose"]
    assert [len(b["tracks"]) for b in r["blocks"] if b["kind"] == "loose"] == [1, 1, 1, 3]
    r = build_order(tracks, {"mode": "date", "loose_mode": "interleave", "interleave_k": 2})
    assert [len(b["tracks"]) for b in r["blocks"] if b["kind"] == "loose"] == [2, 2, 2]


def test_loose_as_units(tracks):
    r = build_order(tracks, {"mode": "date", "loose_mode": "units"})
    assert len(r["blocks"]) == 4 + 6     # 4 albums + 6 loose tracks (k1, k1b both counted)
    assert kinds(r).count("loose") == 6


def test_loose_with_artist(tracks):
    r = build_order(tracks, {"mode": "date", "loose_mode": "with_artist"})
    seq = names(sequence(r))
    assert seq[seq.index("C4") + 1] == "Single Song"
    assert seq[seq.index("A5") + 1:seq.index("A5") + 3] == ["D1", "D2"]   # A is last Zebras album
    assert r["blocks"][-1]["kind"] == "loose"
    assert set(names(r["blocks"][-1]["tracks"])) == {"Kappa Song", "Ep 1"}


def test_loose_move(tracks):
    r = build_order(tracks, {"mode": "date", "loose_mode": "move"})
    assert set(kinds(r)) == {"album"}
    assert set(names(r["moved"])) == LOOSE


def test_loose_exclude(tracks):
    r = build_order(tracks, {"mode": "date", "loose_mode": "exclude"})
    assert set(kinds(r)) == {"album"}
    assert {e["track"].name for e in r["excluded"] if e["reason"] == "loose excluded"} == LOOSE


def test_never_silently_drop(tracks):
    for lm in ("end", "start", "interleave", "units", "with_artist", "move", "exclude"):
        r = build_order(tracks, {"loose_mode": lm})
        out = len(sequence(r)) + len(r["moved"]) + len(r["excluded"])
        assert out == len(tracks), lm


def test_stats(tracks):
    r = build_order(tracks, {"mode": "date"})
    s = stats(sequence(r), r["groups"])
    assert s["albums"] == 4 and s["year_min"] == 1995 and s["year_max"] == 2023


def test_remove_whole_albums(tracks):
    r = build_order(tracks, {"mode": "date", "remove_albums": ["A", "K"]})
    assert "A" not in r["album_order"]
    removed = [e["track"].name for e in r["excluded"] if e["reason"] == "album removed"]
    assert sorted(removed) == ["A1", "A2", "A3", "A4", "A5", "Kappa Song", "Kappa Song"]
    assert len(sequence(r)) + len(r["excluded"]) == len(tracks)
