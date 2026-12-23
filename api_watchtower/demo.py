"""A small local API and invented history, for trying the dashboard without your own endpoints."""

from __future__ import annotations

import json
import random
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import alerts
from .models import CheckResult, parse_config
from .storage import Storage

HISTORY_HOURS = 24
STEP = 300


class DemoApi(BaseHTTPRequestHandler):
    """/orders works, /search is slow, /billing is down and /profile fails now and then."""

    def do_GET(self) -> None:  # noqa: N802
        status = 200
        if self.path == "/search":
            time.sleep(random.uniform(0.35, 0.6))
        elif self.path == "/billing":
            status = 503
        elif self.path == "/profile":
            time.sleep(random.uniform(0.05, 0.12))
            status = 200 if random.random() > 0.15 else 500
        body = json.dumps({"status": "ok" if status == 200 else "error"}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        pass


def start_api() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), DemoApi)
    threading.Thread(target=server.serve_forever, name="demo-api", daemon=True).start()
    return server


def _invented(path: str, minutes_ago: float, at: float, rng: random.Random) -> CheckResult:
    base = {"/orders": 42, "/search": 330, "/billing": 95, "/profile": 80}[path]
    latency = base * rng.lognormvariate(0, 0.18)
    if path == "/search" and minutes_ago < 150:
        latency *= 1.5
    if path == "/billing" and (minutes_ago < 40 or 700 < minutes_ago < 760):
        return CheckResult(at, False, 503, latency, "status", "Status 503, expected 200-299")
    if path == "/profile" and 380 < minutes_ago < 402:
        return CheckResult(at, False, error="timeout", detail="No answer within 5s")
    if path == "/profile" and rng.random() < 0.03:
        return CheckResult(at, False, 500, latency, "status", "Status 500, expected 200-299")
    return CheckResult(at, True, 200, latency)


def seed(storage: Storage, base_url: str, now: float) -> None:
    """Fill the database with a day of results, passed through the real alert rules."""
    rng = random.Random(4)
    for name, path, slow_ms in (("Orders API", "/orders", 200), ("Search API", "/search", 450), ("Billing API", "/billing", 0), ("Profile API", "/profile", 0)):
        config = parse_config({"name": name, "url": base_url + path, "interval_seconds": 30, "timeout_seconds": 5, "slow_ms": slow_ms})
        endpoint = storage.add_endpoint(config, now - HISTORY_HOURS * 3600, 50)
        with storage.transaction():
            for step in range(HISTORY_HOURS * 3600 // STEP, 0, -1):
                at = now - step * STEP
                alerts.record(storage, endpoint.id, _invented(path, step * STEP / 60, at, rng))
