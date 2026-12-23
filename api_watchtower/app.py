"""Local dashboard and its JSON API."""

from __future__ import annotations

import csv
import io
import json
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Any

from flask import Flask, Response, abort, jsonify, render_template, request

from . import __version__, stats
from .config import Settings
from .models import Endpoint, ValidationError, parse_config
from .monitor import Monitor, TooSoon
from .storage import Storage

CONTENT_SECURITY_POLICY = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src data:; connect-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
EXPORT_COLUMNS = ("endpoint", "url", "time", "ok", "status", "latency_ms", "error", "detail")


def _iso(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="seconds")


def _safe_cell(value: Any) -> Any:
    """Stop spreadsheets from running text as a formula."""
    return f"'{value}" if isinstance(value, str) and value[:1] in ("=", "+", "-", "@") else value


def create_app(storage: Storage, monitor: Monitor, settings: Settings, *, demo: bool = False, clock: Callable[[], float] = time.time) -> Flask:
    app = Flask(__name__)
    app.config.update(MAX_CONTENT_LENGTH=32 * 1024, TRUSTED_HOSTS=["127.0.0.1", "localhost"])
    app.json.sort_keys = False  # type: ignore[attr-defined]

    @app.before_request
    def reject_other_sites() -> None:
        _ = request.host  # raises 400 for an unknown host, which stops DNS rebinding
        # Other websites cannot send this content type to a local server without permission.
        if request.method not in ("GET", "HEAD") and not request.is_json:
            abort(415)

    @app.after_request
    def add_security_headers(response: Response) -> Response:
        response.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.errorhandler(ValidationError)
    def invalid(error: ValidationError) -> tuple[Response, int]:
        return jsonify(error=str(error)), 400

    @app.errorhandler(TooSoon)
    def too_soon(error: TooSoon) -> tuple[Response, int]:
        return jsonify(error=str(error)), 429

    @app.errorhandler(404)
    def missing(_: Exception) -> tuple[Response, int]:
        return jsonify(error="Not found. It may have been deleted."), 404

    def find(endpoint_id: int) -> Endpoint:
        return storage.get_endpoint(endpoint_id) or abort(404)

    def window() -> tuple[str, float, float]:
        name = request.args.get("window", "24h")
        if name not in stats.WINDOWS:
            raise ValidationError(f"window must be one of {', '.join(stats.WINDOWS)}")
        now = clock()
        return name, now - stats.WINDOWS[name], now

    def require_permission(data: Any) -> None:
        if not isinstance(data, dict) or data.get("authorized") is not True:
            raise ValidationError("Confirm that you own this endpoint or have permission to monitor it")

    @app.get("/")
    def index() -> str:
        return render_template("index.html", version=__version__, demo=demo)

    @app.get("/api/overview")
    def overview() -> Response:
        _, start, now = window()
        rows = []
        for endpoint in storage.list_endpoints():
            checks = storage.get_checks(endpoint.id, start)
            last = storage.last_check(endpoint.id)
            rows.append({**endpoint.to_dict(), "summary": stats.summarize(checks), "buckets": stats.buckets(checks, start, now),
                         "last_check": asdict(last) if last else None})
        alerts = storage.list_alerts()
        return jsonify(now=now, endpoints=rows, unseen_alerts=sum(not a.seen for a in alerts), webhook=bool(settings.webhook_url))

    @app.post("/api/endpoints")
    def add() -> tuple[Response, int]:
        data = request.get_json(silent=True)
        config = parse_config(data)
        require_permission(data)
        return jsonify(storage.add_endpoint(config, clock(), settings.max_endpoints).to_dict()), 201

    @app.get("/api/endpoints/<int:endpoint_id>")
    def details(endpoint_id: int) -> Response:
        endpoint = find(endpoint_id)
        _, start, now = window()
        checks = storage.get_checks(endpoint_id, start)
        return jsonify(
            **endpoint.to_dict(), start=start, end=now, summary=stats.summarize(checks), buckets=stats.buckets(checks, start, now),
            errors=stats.errors(checks), incidents=[asdict(i) for i in storage.list_incidents(endpoint_id, start)],
            recent=[asdict(c) for c in reversed(checks[-20:])],
        )

    @app.put("/api/endpoints/<int:endpoint_id>")
    def update(endpoint_id: int) -> Response:
        current = find(endpoint_id)
        data = request.get_json(silent=True)
        config = parse_config(data)
        if config.url != current.config.url:
            require_permission(data)
        reset = config.url != current.config.url or config.enabled != current.config.enabled
        storage.update_endpoint(endpoint_id, config, reset=reset, now=clock())
        return jsonify(find(endpoint_id).to_dict())

    @app.delete("/api/endpoints/<int:endpoint_id>")
    def delete(endpoint_id: int) -> tuple[str, int]:
        if not storage.delete_endpoint(endpoint_id):
            abort(404)
        return "", 204

    @app.post("/api/endpoints/<int:endpoint_id>/check")
    def check_now(endpoint_id: int) -> Response:
        endpoint = find(endpoint_id)
        if not endpoint.config.enabled:
            raise ValidationError("This endpoint is paused")
        result = monitor.check_now(endpoint)
        return jsonify(asdict(result) if result else None)

    @app.get("/api/alerts")
    def alerts() -> Response:
        return jsonify([asdict(alert) for alert in storage.list_alerts()])

    @app.post("/api/alerts/seen")
    def alerts_seen() -> tuple[str, int]:
        storage.mark_alerts_seen()
        return "", 204

    @app.get("/api/export.<kind>")
    def export(kind: str) -> Response:
        if kind not in ("csv", "json"):
            abort(404)
        name, start, now = window()
        chosen = request.args.get("endpoint", type=int)
        endpoints = [find(chosen)] if chosen is not None else storage.list_endpoints()
        rows = [
            {"endpoint": e.config.name, "url": e.config.url, "time": _iso(c.at), "ok": c.ok, "status": c.status,
             "latency_ms": None if c.latency_ms is None else round(c.latency_ms, 1), "error": c.error, "detail": c.detail}
            for e in endpoints for c in storage.get_checks(e.id, start)
        ]
        if kind == "json":
            summaries = [{"endpoint": e.config.name, "url": e.config.url, **stats.summarize(storage.get_checks(e.id, start)),
                          "incidents": [{"started": _iso(i.started_at), "ended": _iso(i.ended_at) if i.ended_at else None, "reason": i.reason}
                                        for i in storage.list_incidents(e.id, start)]} for e in endpoints]
            body = json.dumps({"exported": _iso(now), "window": name, "endpoints": summaries, "checks": rows}, indent=2)
        else:
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, EXPORT_COLUMNS, lineterminator="\n")
            writer.writeheader()
            writer.writerows({key: _safe_cell(value) for key, value in row.items()} for row in rows)
            body = buffer.getvalue()
        filename = f"watchtower-{name}-{datetime.fromtimestamp(now, timezone.utc):%Y%m%d-%H%M}.{kind}"
        return Response(body, mimetype="text/csv" if kind == "csv" else "application/json",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    return app
