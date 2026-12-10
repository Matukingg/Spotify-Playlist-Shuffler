import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env(ROOT / ".env")

CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "")
REDIRECT_URI = os.environ.get("REDIRECT_URI", "http://127.0.0.1:8888/callback")
PORT = int(os.environ.get("PORT", "8888"))
HOST = "127.0.0.1"
TOKEN_CACHE = ROOT / ".cache" / "token.json"
BACKUP_DIR = ROOT / "backups"
SCOPES = "playlist-read-private playlist-read-collaborative playlist-modify-private playlist-modify-public"
