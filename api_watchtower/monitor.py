"""Runs checks in the background, within safe request limits."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

from . import alerts
from .checker import check
from .config import Settings
from .models import CheckResult, Endpoint, EndpointConfig
from .storage import Storage

log = logging.getLogger(__name__)
WORKERS = 5
HOST_GAP = 1.0  # seconds between two requests to the same host
MANUAL_GAP = 10.0  # seconds between two checks of one endpoint started by hand
PRUNE_EVERY = 60 * 60


class TooSoon(Exception):
    """A check was asked for again before the minimum wait was over."""


class Monitor:
    """Decides what is due. ``tick`` does one round and can be called without the thread."""

    def __init__(self, storage: Storage, settings: Settings, *, run_check: Callable[[EndpointConfig], CheckResult] = check,
                 clock: Callable[[], float] = time.time) -> None:
        self._storage, self._settings, self._run_check, self._clock = storage, settings, run_check, clock
        self._lock = threading.Lock()
        self._running: set[int] = set()
        self._not_before: dict[int, float] = {}  # set when a server asks us to wait
        self._host_free: dict[str, float] = {}
        self._pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="check")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._next_prune = 0.0

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="monitor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self._pool.shutdown(wait=True, cancel_futures=True)

    def _loop(self) -> None:
        while not self._stop.wait(0.5):
            try:
                self.tick()
            except Exception:  # monitoring must survive a bad round
                log.exception("A monitoring round failed")

    def tick(self) -> int:
        """Start every check that is due and return how many were started."""
        now = self._clock()
        if now >= self._next_prune:
            self._next_prune = now + PRUNE_EVERY
            self._storage.prune(now - self._settings.retention_days * 86400)
        started = 0
        for endpoint in self._storage.list_endpoints():
            if endpoint.config.enabled and self._is_due(endpoint, now) and self._reserve(endpoint, now):
                self._pool.submit(self._work, endpoint)
                started += 1
        return started

    def _is_due(self, endpoint: Endpoint, now: float) -> bool:
        if now < self._not_before.get(endpoint.id, 0):
            return False
        last = self._storage.last_check(endpoint.id)
        return last is None or now - last.at >= endpoint.config.interval_seconds

    def _reserve(self, endpoint: Endpoint, now: float) -> bool:
        """Claim the endpoint and its host, unless either is busy."""
        host = urlsplit(endpoint.config.url).netloc.lower()
        with self._lock:
            if endpoint.id in self._running or now < self._host_free.get(host, 0):
                return False
            self._running.add(endpoint.id)
            self._host_free[host] = now + HOST_GAP
            return True

    def _work(self, endpoint: Endpoint) -> CheckResult | None:
        try:
            result = self._run_check(endpoint.config)
            current = self._storage.get_endpoint(endpoint.id)
            if current is None or current.config.url != endpoint.config.url or not current.config.enabled:
                return None  # changed while the check was running
            if result.retry_after:
                self._not_before[endpoint.id] = result.at + result.retry_after
            for alert in alerts.record(self._storage, endpoint.id, result):
                log.info(alert.message)
                alerts.deliver(self._storage, alert, self._settings.webhook_url)
            return result
        except Exception:
            log.exception("A check failed unexpectedly")
            return None
        finally:
            with self._lock:
                self._running.discard(endpoint.id)

    def check_now(self, endpoint: Endpoint) -> CheckResult | None:
        """Run one check right away, at most every few seconds."""
        now = self._clock()
        last = self._storage.last_check(endpoint.id)
        if last and now - last.at < MANUAL_GAP:
            raise TooSoon(f"Wait {MANUAL_GAP - (now - last.at):.0f} seconds before checking again")
        if now < self._not_before.get(endpoint.id, 0):
            raise TooSoon("The server asked for a pause. Try again later.")
        if not self._reserve(endpoint, now):
            raise TooSoon("This host is being checked already. Try again in a moment.")
        return self._work(endpoint)
