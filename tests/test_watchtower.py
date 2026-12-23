"""Checks run against a small server on this computer. No test uses the internet."""

from __future__ import annotations

import csv
import io
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from api_watchtower import alerts, demo, stats
from api_watchtower.app import create_app
from api_watchtower.checker import check
from api_watchtower.config import ConfigError, Settings
from api_watchtower.models import CheckResult, EndpointConfig, ValidationError, parse_config, status_matches
from api_watchtower.monitor import Monitor, TooSoon
from api_watchtower.storage import Storage

NOW = 1_800_000_000.0


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> float:
        return self.now


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        if self.path == "/timeout":
            time.sleep(1.5)
        status = {"/error": 500, "/busy": 429, "/moved": 302}.get(self.path, 200)
        self.send_response(status)
        if self.path == "/busy":
            self.send_header("Retry-After", "120")
        if self.path == "/moved":
            self.send_header("Location", "/ok")
        body = f"hello {self.headers.get('Authorization', 'nobody')}".encode()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command == "GET":
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass

    do_HEAD = do_GET  # noqa: N815

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def server():
    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{http.server_port}"
    http.shutdown()


@pytest.fixture
def storage():
    store = Storage(":memory:")
    yield store
    store.close()


def config(**changes) -> EndpointConfig:
    return parse_config({"name": "API", "url": "https://api.example.com/health", **changes})


def ok(at, latency=50.0):
    return CheckResult(at, True, 200, latency)


def bad(at, detail="Status 500", error="status"):
    return CheckResult(at, False, 500, 20.0, error, detail)


# Input

@pytest.mark.parametrize("changes, message", [
    ({"name": " "}, "name"), ({"url": "ftp://x.example"}, "http"), ({"url": "example.com"}, "http"), ({"url": "https://a b.example"}, "http"),
    ({"url": "https://user:pw@api.example.com"}, "password"), ({"method": "DELETE"}, "GET and HEAD"), ({"interval_seconds": 5}, "30"),
    ({"interval_seconds": "60"}, "whole number"), ({"timeout_seconds": 31}, "30"), ({"expected_status": "ok"}, "look like"),
    ({"method": "HEAD", "expected_text": "x"}, "HEAD"), ({"token_variable": "PATH"}, "WATCHTOWER_TOKEN_"),
    ({"url": "http://api.example.com", "token_variable": "WATCHTOWER_TOKEN_A"}, "https"), ({"enabled": "yes"}, "enabled"),
])
def test_invalid_endpoints(changes, message):
    with pytest.raises(ValidationError, match=message):
        config(**changes)


def test_status_rules():
    assert status_matches(204, "200-299") and status_matches(304, "200, 304".replace(" ", ""))
    assert not status_matches(301, "200-299,404")


def test_settings():
    settings = Settings.from_env({"WATCHTOWER_WEBHOOK_URL": "https://hooks.example.com/secret", "WATCHTOWER_PORT": "6000"})
    assert settings.port == 6000 and "secret" not in repr(settings)
    for env in ({"WATCHTOWER_PORT": "80"}, {"WATCHTOWER_RETENTION_DAYS": "x"}, {"WATCHTOWER_WEBHOOK_URL": "http://x.example"}):
        with pytest.raises(ConfigError):
            Settings.from_env(env)


# Checking real answers

@pytest.mark.parametrize("path, changes, good, error", [
    ("/ok", {}, True, None), ("/ok", {"method": "HEAD"}, True, None), ("/error", {}, False, "status"), ("/error", {"expected_status": "500"}, True, None),
    ("/ok", {"expected_text": "hello"}, True, None), ("/ok", {"expected_text": "absent"}, False, "content"),
    ("/moved", {}, False, "status"), ("/timeout", {"timeout_seconds": 1}, False, "timeout"),
])
def test_check(server, path, changes, good, error):
    result = check(config(url=server + path, **changes), {})
    assert (result.ok, result.error) == (good, error)
    if good:
        assert result.latency_ms > 0


def test_check_failures_without_an_answer():
    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        port = unused.getsockname()[1]
    assert check(config(url=f"http://127.0.0.1:{port}/", timeout_seconds=5), {}).error in ("connection", "timeout")
    assert check(config(url="http://missing.invalid/"), {}).error == "dns"


def test_tls_problem_is_reported(server):
    assert check(config(url=server.replace("http://", "https://")), {}).error == "tls"


def test_token_comes_from_the_environment(server):
    settings = config(url=server + "/ok", token_variable="WATCHTOWER_TOKEN_A", expected_text="Bearer example-value")
    assert check(settings, {"WATCHTOWER_TOKEN_A": "example-value"}).ok
    missing = check(settings, {})
    assert missing.error == "config" and "not set" in missing.detail


# State changes and alerts

def test_down_and_recovery(storage):
    endpoint = storage.add_endpoint(config(), NOW, 10)
    feed = lambda result: [a.kind for a in alerts.record(storage, endpoint.id, result)]  # noqa: E731
    assert feed(ok(NOW)) == [] and storage.get_endpoint(endpoint.id).state == "up"
    assert feed(bad(NOW + 60)) == [] and feed(bad(NOW + 120)) == []
    assert feed(bad(NOW + 180)) == ["down"]
    assert feed(bad(NOW + 240)) == []  # one alert per outage
    incident, = storage.list_incidents(endpoint.id, 0)
    assert (incident.started_at, incident.ended_at) == (NOW + 60, None)
    assert feed(ok(NOW + 660)) == ["recovered"]
    assert "10 minutes" in storage.list_alerts()[0].message
    assert storage.list_incidents(endpoint.id, 0)[0].ended_at == NOW + 660


def test_single_failures_do_not_alert(storage):
    endpoint = storage.add_endpoint(config(failure_threshold=2), NOW, 10)
    for n in range(10):
        assert alerts.record(storage, endpoint.id, bad(NOW + n) if n % 2 else ok(NOW + n)) == []


def test_slow_alerts_need_several_checks(storage):
    endpoint = storage.add_endpoint(config(slow_ms=100), NOW, 10)
    speeds = [50, 200, 200, 50, 200, 200, 200, 200, 50, 50, 50]
    kinds = [[a.kind for a in alerts.record(storage, endpoint.id, ok(NOW + n, speed))] for n, speed in enumerate(speeds)]
    assert [(n, k) for n, k in enumerate(kinds) if k] == [(6, ["slow"]), (10, ["normal"])]


def test_webhook_delivery_hides_the_address(storage, caplog):
    endpoint = storage.add_endpoint(config(), NOW, 10)
    alert = storage.add_alert(endpoint.id, "down", "API is down", NOW)
    sent = []

    def post(url, **options):
        sent.append(options["json"]["content"])
        response = requests.Response()
        response.status_code, response.url = (200 if len(sent) == 1 else 500), url
        return response

    alerts.deliver(storage, alert, "https://hooks.example.com/secret", post)
    assert sent == ["API is down"] and storage.list_alerts()[0].delivery == "sent"
    alerts.deliver(storage, alert, "https://hooks.example.com/secret", post)
    assert storage.list_alerts()[0].delivery == "failed" and "secret" not in caplog.text


# Scheduling

@pytest.fixture
def monitored(storage):
    clock, calls = Clock(), []
    answers = {}

    def fake(settings):
        calls.append(settings.name)
        return answers.get(settings.name) or ok(clock.now)

    monitor = Monitor(storage, Settings(), run_check=fake, clock=clock)
    yield monitor, clock, calls, answers
    monitor.stop()


def settle(monitor):
    deadline = time.monotonic() + 5
    while monitor._running and time.monotonic() < deadline:
        time.sleep(0.005)
    assert not monitor._running


def test_interval_is_respected(storage, monitored):
    monitor, clock, calls, _ = monitored
    storage.add_endpoint(config(interval_seconds=60), NOW, 10)
    for second in range(0, 181):
        clock.now = NOW + second
        monitor.tick()
        settle(monitor)
    assert len(calls) == 4  # at 0, 60, 120 and 180 seconds


def test_one_host_is_not_flooded(storage, monitored):
    monitor, clock, calls, _ = monitored
    for n in range(4):
        storage.add_endpoint(config(name=f"same{n}"), NOW, 10)
    storage.add_endpoint(config(name="other", url="https://other.example.com/"), NOW, 10)
    assert monitor.tick() == 2  # one per host
    settle(monitor)
    clock.now += 0.5
    assert monitor.tick() == 0
    clock.now += 0.5
    assert monitor.tick() == 1


def test_paused_endpoints_and_server_requested_pauses(storage, monitored):
    monitor, clock, calls, answers = monitored
    storage.add_endpoint(config(name="paused", enabled=False), NOW, 10)
    storage.add_endpoint(config(name="busy", interval_seconds=30), NOW, 10)
    answers["busy"] = CheckResult(NOW, False, 429, 5.0, "status", "Status 429", retry_after=120)
    monitor.tick()
    settle(monitor)
    clock.now = NOW + 60
    assert monitor.tick() == 0
    clock.now = NOW + 121
    assert monitor.tick() == 1 and "paused" not in calls


def test_retry_after_is_read(server):
    assert check(config(url=server + "/busy"), {}).retry_after == 120


def test_manual_checks_are_limited(storage, monitored):
    monitor, clock, calls, _ = monitored
    endpoint = storage.add_endpoint(config(), NOW, 10)
    assert monitor.check_now(endpoint).ok
    clock.now += 5
    with pytest.raises(TooSoon, match="5 seconds"):
        monitor.check_now(endpoint)
    clock.now += 6
    assert monitor.check_now(endpoint).ok


def test_background_thread_runs_real_checks(storage, server):
    storage.add_endpoint(config(url=server + "/ok"), time.time(), 10)
    monitor = Monitor(storage, Settings())
    monitor.start()
    deadline = time.monotonic() + 5
    while not storage.last_check(1) and time.monotonic() < deadline:
        time.sleep(0.05)
    monitor.stop()
    assert storage.last_check(1).ok


# Storage and statistics

def test_data_survives_restart_and_old_history_is_removed(tmp_path):
    store = Storage(tmp_path / "w.db")
    endpoint = store.add_endpoint(config(), NOW, 1)
    store.add_checks(endpoint.id, [ok(NOW - 100), ok(NOW)])
    with pytest.raises(ValidationError, match="limit"):
        store.add_endpoint(config(), NOW, 1)
    store.close()
    store = Storage(tmp_path / "w.db")
    assert store.list_endpoints()[0].config == config() and store.prune(NOW - 50) == 1
    assert store.delete_endpoint(endpoint.id) and store.get_checks(endpoint.id, 0) == []
    store.close()


def test_failed_transactions_leave_nothing(storage):
    with pytest.raises(RuntimeError):
        with storage.transaction():
            storage.add_endpoint(config(), NOW, 10)
            raise RuntimeError
    assert storage.list_endpoints() == []


def test_statistics():
    checks = [ok(n, float(n + 1)) for n in range(99)] + [bad(99)]
    summary = stats.summarize(checks)
    assert (summary["uptime"], summary["failed"], summary["p50_ms"], summary["p95_ms"]) == (99.0, 1, 50.0, 95.0)
    assert stats.summarize([])["uptime"] is None and stats.percentile([], 0.5) is None
    parts = stats.buckets(checks, 0, 100, 10)
    assert [p["checks"] for p in parts] == [10] * 10 and parts[9]["failed"] == 1 and parts[0]["average_ms"] == 5.5
    assert stats.buckets([], 0, 100, 10)[0]["average_ms"] is None
    assert stats.errors([bad(1), bad(2), bad(3, "x", "timeout")])[0] == {"error": "status", "detail": "Status 500", "count": 2, "last_at": 2}


# Dashboard

@pytest.fixture
def client(storage, monitored):
    monitor, clock, _, _ = monitored
    return create_app(storage, monitor, Settings(max_endpoints=3), clock=clock).test_client()


BODY = {"name": "API", "url": "https://api.example.com/health", "authorized": True}


def test_endpoint_management(client, storage):
    assert "own this endpoint" in client.post("/api/endpoints", json={**BODY, "authorized": False}).json["error"]
    created = client.post("/api/endpoints", json=BODY)
    assert created.status_code == 201 and created.json["state"] == "unknown"
    path = f"/api/endpoints/{created.json['id']}"
    renamed = client.put(path, json={**BODY, "name": "Renamed", "authorized": False})
    assert renamed.json["name"] == "Renamed"  # same address, so no new confirmation
    assert client.put(path, json={**BODY, "url": "https://new.example.com/", "authorized": False}).status_code == 400
    assert client.put(path, json={**BODY, "enabled": False}).json["state"] == "paused"
    assert client.post(f"{path}/check", json={}).status_code == 400
    assert client.delete(path, json={}).status_code == 204
    assert client.get(path).status_code == 404 and client.delete(path, json={}).status_code == 404


def test_changing_the_address_starts_over(client, storage):
    identifier = client.post("/api/endpoints", json={**BODY, "failure_threshold": 1}).json["id"]
    alerts.record(storage, identifier, bad(NOW))
    assert storage.get_endpoint(identifier).state == "down"
    client.put(f"/api/endpoints/{identifier}", json={**BODY, "url": "https://new.example.com/"})
    assert storage.get_endpoint(identifier).state == "unknown" and storage.list_incidents(identifier, 0)[0].ended_at


def test_overview_details_and_alerts(client, storage):
    identifier = client.post("/api/endpoints", json={**BODY, "failure_threshold": 1}).json["id"]
    assert client.post(f"/api/endpoints/{identifier}/check", json={}).json["ok"]
    assert client.post(f"/api/endpoints/{identifier}/check", json={}).status_code == 429
    alerts.record(storage, identifier, bad(NOW + 1))
    storage.add_checks(identifier, [ok(NOW - 5000)])
    overview = client.get("/api/overview").json
    assert overview["unseen_alerts"] == 1 and overview["endpoints"][0]["state"] == "down"
    assert client.get(f"/api/endpoints/{identifier}?window=1h").json["summary"]["checks"] == 2
    assert client.get(f"/api/endpoints/{identifier}?window=24h").json["summary"]["checks"] == 3
    assert client.get("/api/overview?window=2y").status_code == 400
    client.post("/api/alerts/seen", json={})
    assert client.get("/api/overview").json["unseen_alerts"] == 0 and client.get("/api/alerts").json[0]["kind"] == "down"


def test_export(client, storage):
    identifier = client.post("/api/endpoints", json={**BODY, "name": "=1+1"}).json["id"]
    storage.add_checks(identifier, [ok(NOW - 10), bad(NOW - 5)])
    rows = list(csv.DictReader(io.StringIO(client.get("/api/export.csv").text)))
    assert [r["ok"] for r in rows] == ["True", "False"] and rows[0]["endpoint"] == "'=1+1"
    data = client.get(f"/api/export.json?endpoint={identifier}&window=1h").json
    assert data["endpoints"][0]["uptime"] == 50.0 and len(data["checks"]) == 2
    assert client.get("/api/export.xml").status_code == 404 and client.get("/api/export.csv?endpoint=99").status_code == 404


def test_other_websites_cannot_use_the_api(client):
    assert client.post("/api/endpoints", data='{"name": "x"}', content_type="text/plain").status_code == 415
    assert client.get("/api/overview", headers={"Host": "attacker.example"}).status_code == 400
    page = client.get("/")
    assert page.status_code == 200 and "default-src 'none'" in page.headers["Content-Security-Policy"]


def test_demo(storage):
    api = demo.start_api()
    base = f"http://127.0.0.1:{api.server_port}"
    now = time.time()
    demo.seed(storage, base, now)
    states = {e.config.name: e.state for e in storage.list_endpoints()}
    assert states == {"Orders API": "up", "Search API": "up", "Billing API": "down", "Profile API": "up"}
    assert check(config(url=base + "/orders"), {}).ok and check(config(url=base + "/billing"), {}).status == 503
    api.shutdown()
