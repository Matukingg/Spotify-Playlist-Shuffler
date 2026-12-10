# Album Shuffler

Local web app that reorders Spotify playlists **by album**: it changes the order of the
albums without breaking the track order inside each one. It runs on your computer and
you use it from the browser.

- Album order: random (seeded, optionally avoiding the same artist twice in a row),
  release date, artist, album name, date added, length, reverse, or "only fix the order
  inside albums".
- Loose tracks (songs that aren't really "an album" in the playlist): a block at the end or
  start, interleaved, shuffled as 1-track albums, placed next to an album by the same
  artist, moved to a separate playlist, or excluded.
- Extras: remove duplicates, complete partial albums, stats, CSV/JSON export.
- Safe writes: creates a new playlist by default. Overwriting the original always saves a
  backup first (`backups/`), and the playlist page has a "Restore" button for each backup.
  After every write the app reads the playlist back from Spotify and checks the result.

## Setup

1. **Create a Spotify app** at <https://developer.spotify.com/dashboard> (the app owner needs
   Spotify Premium for the Personal / Development tier).
   - Redirect URI: `http://127.0.0.1:8888/callback` (it must be exactly this: Spotify no
     longer accepts `localhost`).
   - APIs used: *Web API*.
   - Under *User Management*, add your own Spotify account if it isn't the owner.
2. **Configure**: copy `.env.example` to `.env` and set `SPOTIFY_CLIENT_ID`.
   No client secret is needed (the app logs in with Authorization Code + PKCE).
3. **Install** (Python 3.11+):
   ```bash
   python3 -m venv .venv
   .venv/bin/pip install -r requirements.txt
   ```

## Run

```bash
.venv/bin/python -m app
```

This opens `http://127.0.0.1:8888` in your browser. Click **Connect with Spotify**. The
token is cached in `.cache/token.json` and refreshed automatically. "Log out" deletes it.

## Tests

```bash
.venv/bin/python -m pytest
```

- `tests/test_ordering.py`: the pure ordering logic (`app/model.py`, `app/ordering.py`)
  against the fake playlist in `tests/fixtures/mixed.json`.
- `tests/test_verify.py`: the post-write verifier (`app/verify.py`), with valid and
  deliberately broken results.
- `tests/test_server.py`: the whole flow (apply, backup, restore, retry, snapshot
  conflict) against an in-memory fake of Spotify.

## Notes on the 2026 Spotify API

- Playlist contents use `/playlists/{id}/items` (not `/tracks`). Each entry's track is
  under `item`; the parser also accepts the old `track` key.
- New playlists are created with `POST /me/playlists` and copy the original's
  public/private setting.
- Local files can't be added through the API, so they never appear in a result. The app
  warns you, and when overwriting it asks you to confirm that they will be lost.
- Podcast episodes are kept and treated as loose tracks.
- On HTTP 429 the app waits for `Retry-After`. If Spotify asks for a wait longer than
  2 minutes (quota exceeded), it shows an error instead.

## Layout

```
app/
  model.py      pure: parse API items, group albums, classify loose, warnings, duplicates
  ordering.py   pure: all ordering modes and loose-track strategies
  verify.py     pure: post-write checks
  auth.py       PKCE login + token cache/refresh
  spotify.py    minimal httpx client (pagination, 429, 401 refresh)
  server.py     FastAPI routes, backups, apply/verify/restore
  static/       vanilla HTML/JS/CSS UI
```
