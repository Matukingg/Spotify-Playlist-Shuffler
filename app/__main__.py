import threading
import webbrowser

import uvicorn

from . import config


def main() -> None:
    url = f"http://{config.HOST}:{config.PORT}"
    if not config.CLIENT_ID:
        print("⚠  SPOTIFY_CLIENT_ID is not set: copy .env.example to .env and fill it in (see README).")
    print(f"Album Shuffler running at {url}")
    threading.Timer(1.0, webbrowser.open, (url,)).start()
    # reload=True: picks up code changes without restarting by hand (only watches app/)
    uvicorn.run("app.server:app", host=config.HOST, port=config.PORT, log_level="warning",
                reload=True, reload_dirs=[str(config.ROOT / "app")])


if __name__ == "__main__":
    main()
