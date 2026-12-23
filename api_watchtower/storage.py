"""SQLite storage for endpoints, checks, incidents and alerts."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from .models import CheckResult, Endpoint, EndpointConfig, ValidationError

SCHEMA_VERSION = 1
SCHEMA = """
CREATE TABLE endpoints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL, url TEXT NOT NULL, method TEXT NOT NULL,
    interval_seconds INTEGER NOT NULL, timeout_seconds INTEGER NOT NULL,
    expected_status TEXT NOT NULL, expected_text TEXT NOT NULL,
    slow_ms INTEGER NOT NULL, failure_threshold INTEGER NOT NULL,
    token_variable TEXT NOT NULL, enabled INTEGER NOT NULL,
    created_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'unknown', slow INTEGER NOT NULL DEFAULT 0,
    failures INTEGER NOT NULL DEFAULT 0, slow_checks INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE checks (
    endpoint_id INTEGER NOT NULL REFERENCES endpoints (id) ON DELETE CASCADE,
    at REAL NOT NULL, ok INTEGER NOT NULL, status INTEGER, latency_ms REAL, error TEXT, detail TEXT NOT NULL
);
CREATE INDEX checks_by_time ON checks (endpoint_id, at);
CREATE TABLE incidents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint_id INTEGER NOT NULL REFERENCES endpoints (id) ON DELETE CASCADE,
    started_at REAL NOT NULL, ended_at REAL, reason TEXT NOT NULL
);
CREATE TABLE alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    endpoint_id INTEGER NOT NULL REFERENCES endpoints (id) ON DELETE CASCADE,
    kind TEXT NOT NULL, message TEXT NOT NULL, created_at REAL NOT NULL,
    delivery TEXT NOT NULL DEFAULT 'none', seen INTEGER NOT NULL DEFAULT 0
);
"""
CONFIG_FIELDS = tuple(f.name for f in fields(EndpointConfig))


@dataclass(frozen=True)
class Incident:
    id: int
    endpoint_id: int
    started_at: float
    ended_at: float | None
    reason: str


@dataclass(frozen=True)
class Alert:
    id: int
    endpoint_id: int
    kind: str  # down, recovered, slow or normal
    message: str
    created_at: float
    delivery: str  # none, sent or failed
    seen: bool


def _endpoint(row: sqlite3.Row) -> Endpoint:
    values = {name: row[name] for name in CONFIG_FIELDS}
    config = EndpointConfig(**{**values, "enabled": bool(values["enabled"])})
    return Endpoint(row["id"], config, row["created_at"], row["state"], bool(row["slow"]), row["failures"], row["slow_checks"])


class Storage:
    """One connection shared by all threads, protected by a lock."""

    def __init__(self, path: Path | str) -> None:
        self._lock = threading.RLock()
        self._depth = 0
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys = ON")
        self._db.execute("PRAGMA journal_mode = WAL")
        version = self._db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError("The database was created by a newer version of api-watchtower")
        if version == 0:
            self._db.executescript(f"BEGIN; {SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Group several calls so that all of them succeed or none do."""
        with self._lock:
            self._depth += 1
            try:
                yield self._db
                if self._depth == 1:
                    self._db.commit()
            except BaseException:
                if self._depth == 1:
                    self._db.rollback()
                raise
            finally:
                self._depth -= 1

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # Endpoints

    def add_endpoint(self, config: EndpointConfig, now: float, limit: int) -> Endpoint:
        with self.transaction() as db:
            if db.execute("SELECT COUNT(*) FROM endpoints").fetchone()[0] >= limit:
                raise ValidationError(f"The limit of {limit} endpoints is reached")
            values = {**asdict(config), "created_at": now}
            cursor = db.execute(
                f"INSERT INTO endpoints ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", tuple(values.values()))
            return Endpoint(cursor.lastrowid or 0, config, now)

    def update_endpoint(self, endpoint_id: int, config: EndpointConfig, *, reset: bool, now: float) -> None:
        """Save new settings. ``reset`` starts the state over, for a new address or a pause."""
        with self.transaction() as db:
            db.execute(f"UPDATE endpoints SET {', '.join(f'{n} = ?' for n in CONFIG_FIELDS)} WHERE id = ?",
                       (*(getattr(config, n) for n in CONFIG_FIELDS), endpoint_id))
            if reset:
                db.execute("UPDATE endpoints SET state = 'unknown', slow = 0, failures = 0, slow_checks = 0 WHERE id = ?", (endpoint_id,))
                self.close_incident(endpoint_id, now)

    def save_state(self, endpoint: Endpoint) -> None:
        with self.transaction() as db:
            db.execute("UPDATE endpoints SET state = ?, slow = ?, failures = ?, slow_checks = ? WHERE id = ?",
                       (endpoint.state, endpoint.slow, endpoint.failures, endpoint.slow_checks, endpoint.id))

    def get_endpoint(self, endpoint_id: int) -> Endpoint | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM endpoints WHERE id = ?", (endpoint_id,)).fetchone()
        return _endpoint(row) if row else None

    def list_endpoints(self) -> list[Endpoint]:
        with self._lock:
            return [_endpoint(row) for row in self._db.execute("SELECT * FROM endpoints ORDER BY name COLLATE NOCASE, id")]

    def delete_endpoint(self, endpoint_id: int) -> bool:
        with self.transaction() as db:
            return db.execute("DELETE FROM endpoints WHERE id = ?", (endpoint_id,)).rowcount > 0

    # Checks

    def add_checks(self, endpoint_id: int, results: Iterable[CheckResult]) -> None:
        with self.transaction() as db:
            db.executemany("INSERT INTO checks (endpoint_id, at, ok, status, latency_ms, error, detail) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           [(endpoint_id, r.at, r.ok, r.status, r.latency_ms, r.error, r.detail) for r in results])

    def get_checks(self, endpoint_id: int, since: float) -> list[CheckResult]:
        """Results from oldest to newest."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM checks WHERE endpoint_id = ? AND at >= ? ORDER BY at", (endpoint_id, since)).fetchall()
        return [CheckResult(r["at"], bool(r["ok"]), r["status"], r["latency_ms"], r["error"], r["detail"]) for r in rows]

    def nth_last_time(self, endpoint_id: int, position: int) -> float | None:
        """When the check `position` places from the newest took place, counting from 1."""
        with self._lock:
            row = self._db.execute("SELECT at FROM checks WHERE endpoint_id = ? ORDER BY at DESC LIMIT 1 OFFSET ?", (endpoint_id, position - 1)).fetchone()
        return row["at"] if row else None

    def last_check(self, endpoint_id: int) -> CheckResult | None:
        with self._lock:
            r = self._db.execute("SELECT * FROM checks WHERE endpoint_id = ? ORDER BY at DESC LIMIT 1", (endpoint_id,)).fetchone()
        return CheckResult(r["at"], bool(r["ok"]), r["status"], r["latency_ms"], r["error"], r["detail"]) if r else None

    def prune(self, before: float) -> int:
        """Delete old history and return the number of removed checks."""
        with self.transaction() as db:
            db.execute("DELETE FROM alerts WHERE created_at < ?", (before,))
            db.execute("DELETE FROM incidents WHERE ended_at < ?", (before,))
            return db.execute("DELETE FROM checks WHERE at < ?", (before,)).rowcount

    # Incidents

    def open_incident(self, endpoint_id: int, started_at: float, reason: str) -> None:
        with self.transaction() as db:
            db.execute("INSERT INTO incidents (endpoint_id, started_at, reason) VALUES (?, ?, ?)", (endpoint_id, started_at, reason))

    def close_incident(self, endpoint_id: int, ended_at: float) -> Incident | None:
        """End the open incident, if there is one, and return it."""
        with self.transaction() as db:
            row = db.execute("SELECT * FROM incidents WHERE endpoint_id = ? AND ended_at IS NULL", (endpoint_id,)).fetchone()
            if row is None:
                return None
            db.execute("UPDATE incidents SET ended_at = ? WHERE id = ?", (ended_at, row["id"]))
            return Incident(**{**dict(row), "ended_at": ended_at})

    def list_incidents(self, endpoint_id: int, since: float) -> list[Incident]:
        with self._lock:
            return [Incident(**dict(row)) for row in self._db.execute(
                "SELECT * FROM incidents WHERE endpoint_id = ? AND (ended_at IS NULL OR ended_at >= ?) ORDER BY started_at DESC", (endpoint_id, since))]

    # Alerts

    def add_alert(self, endpoint_id: int, kind: str, message: str, now: float) -> Alert:
        with self.transaction() as db:
            cursor = db.execute("INSERT INTO alerts (endpoint_id, kind, message, created_at) VALUES (?, ?, ?, ?)", (endpoint_id, kind, message, now))
            return Alert(cursor.lastrowid or 0, endpoint_id, kind, message, now, "none", False)

    def set_delivery(self, alert_id: int, delivery: str) -> None:
        with self.transaction() as db:
            db.execute("UPDATE alerts SET delivery = ? WHERE id = ?", (delivery, alert_id))

    def list_alerts(self, limit: int = 100) -> list[Alert]:
        with self._lock:
            return [Alert(**{**dict(row), "seen": bool(row["seen"])}) for row in self._db.execute(
                "SELECT * FROM alerts ORDER BY created_at DESC, id DESC LIMIT ?", (limit,))]

    def mark_alerts_seen(self) -> None:
        with self.transaction() as db:
            db.execute("UPDATE alerts SET seen = 1 WHERE seen = 0")
