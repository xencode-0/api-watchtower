"""Command line: run the dashboard, or try it with demo data."""

from __future__ import annotations

import argparse
import logging
import os
import sqlite3
import sys
import threading
import time
import webbrowser
from dataclasses import replace

from dotenv import load_dotenv

from . import __version__, demo
from .app import create_app
from .config import ConfigError, Settings
from .monitor import Monitor
from .storage import Storage


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="api-watchtower", description="Monitor the uptime and speed of your APIs.")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("command", nargs="?", choices=("serve", "demo"), default="serve",
                        help="serve: your own endpoints (default). demo: a local test API with invented history")
    parser.add_argument("--port", type=int, help="overrides WATCHTOWER_PORT")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    return parser


def run(settings: Settings, *, is_demo: bool, open_browser: bool) -> None:
    storage = Storage(":memory:" if is_demo else settings.database_path)
    api = None
    if is_demo:
        settings = replace(settings, webhook_url=None)  # never send alerts about invented outages
        api = demo.start_api()
        demo.seed(storage, f"http://127.0.0.1:{api.server_port}", time.time())
    monitor = Monitor(storage, settings)
    app = create_app(storage, monitor, settings, demo=is_demo)
    url = f"http://127.0.0.1:{settings.port}"
    print(f"api-watchtower is running at {url} (press Ctrl+C to stop)", flush=True)
    if open_browser:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    monitor.start()
    try:
        app.run(host="127.0.0.1", port=settings.port, debug=False, threaded=True)
    finally:
        monitor.stop()
        if api:
            api.shutdown()
        storage.close()


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    try:
        load_dotenv()
        settings = Settings.from_env(os.environ)
        if args.port is not None:
            settings = replace(settings, port=args.port)
        run(settings, is_demo=args.command == "demo", open_browser=not args.no_browser)
    except (ConfigError, OSError, sqlite3.Error, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
