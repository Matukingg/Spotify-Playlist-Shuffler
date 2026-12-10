import copy
import json
from pathlib import Path

import pytest

from app.model import parse_items
from app.ordering import build_order, sequence
from app.verify import verify

FIX = Path(__file__).parent / "fixtures"


@pytest.fixture
def setup():
    tracks = parse_items(json.loads((FIX / "mixed.json").read_text())["items"])
    r = build_order(tracks, {"mode": "date", "loose_mode": "end"})
    seq = sequence(r)
    albums = {g.id: g for g in r["groups"] if not g.loose}
    return r, seq, albums


def run(r, seq, albums, actual):
    checks = verify([t.uri for t in seq], actual, albums, r["options"], r["album_order"])
    return {c["name"]: c["ok"] for c in checks}


def test_valid(setup):
    r, seq, albums = setup
    assert all(run(r, seq, albums, copy.deepcopy(seq)).values())


def test_valid_random(setup):
    tracks = parse_items(json.loads((FIX / "mixed.json").read_text())["items"])
    r = build_order(tracks, {"mode": "random", "seed": 3, "avoid_same_artist": True})
    seq = sequence(r)
    albums = {g.id: g for g in r["groups"] if not g.loose}
    assert all(run(r, seq, albums, seq).values())


def test_detects_split_album(setup):
    r, seq, albums = setup
    actual = list(seq)
    actual.append(actual.pop(0))       # move first track of first album to the end
    res = run(r, seq, albums, actual)
    assert not res["Track sequence matches exactly"]
    assert not res["Each album is one contiguous block"]


def test_detects_internal_disorder(setup):
    r, seq, albums = setup
    actual = list(seq)
    actual[0], actual[1] = actual[1], actual[0]
    res = run(r, seq, albums, actual)
    assert not res["Disc/track numbers strictly increase inside each album"]
    assert res["Each album is one contiguous block"]


def test_detects_wrong_album_order(setup):
    r, seq, albums = setup
    blocks = [b["tracks"] for b in r["blocks"]]
    blocks[0], blocks[1] = blocks[1], blocks[0]
    actual = [t for b in blocks for t in b]
    res = run(r, seq, albums, actual)
    assert not res["Album order matches the chosen mode"]
    assert res["Track count is as expected"]


def test_detects_missing_track(setup):
    r, seq, albums = setup
    res = run(r, seq, albums, seq[:-1])
    assert not res["Track count is as expected"]
    assert not res["Track sequence matches exactly"]


def test_sequence_only(setup):
    _, seq, _ = setup
    checks = verify([t.uri for t in seq], seq)
    assert [c["name"] for c in checks] == ["Track sequence matches exactly", "Track count is as expected"]
    assert all(c["ok"] for c in checks)
