"""Decides when an endpoint changes state, and delivers the resulting alerts."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace

import requests

from .models import CheckResult, Endpoint
from .storage import Alert, Storage

log = logging.getLogger(__name__)
SLOW_CHECKS = 3
"""Slow answers in a row before an alert, and normal ones before it clears."""


def format_duration(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "less than a minute"
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = [f"{amount} {unit}{'s' if amount != 1 else ''}" for amount, unit in ((days, "day"), (hours, "hour"), (minutes, "minute")) if amount]
    return " ".join(parts[:2])


def record(storage: Storage, endpoint_id: int, result: CheckResult) -> list[Alert]:
    """Store a result, update the endpoint's state and return new alerts."""
    with storage.transaction():
        endpoint = storage.get_endpoint(endpoint_id)
        if endpoint is None:
            return []  # deleted while the check was running
        storage.add_checks(endpoint_id, [result])
        updated, alerts = (_succeeded if result.ok else _failed)(storage, endpoint, result)
        storage.save_state(updated)
        return alerts


def _failed(storage: Storage, endpoint: Endpoint, result: CheckResult) -> tuple[Endpoint, list[Alert]]:
    failures = endpoint.failures + 1
    updated = replace(endpoint, failures=failures, slow=False, slow_checks=0)
    if endpoint.state == "down" or failures < endpoint.config.failure_threshold:
        return updated, []
    # The outage began with the first of these failures, not with the one that crossed the limit.
    started = storage.nth_last_time(endpoint.id, failures) or result.at
    storage.open_incident(endpoint.id, started, result.detail)
    message = f"{endpoint.config.name} is down: {result.detail}"
    return replace(updated, state="down"), [storage.add_alert(endpoint.id, "down", message, result.at)]


def _succeeded(storage: Storage, endpoint: Endpoint, result: CheckResult) -> tuple[Endpoint, list[Alert]]:
    alerts = []
    if endpoint.state == "down":
        incident = storage.close_incident(endpoint.id, result.at)
        length = f" after {format_duration(result.at - incident.started_at)}" if incident else ""
        alerts.append(storage.add_alert(endpoint.id, "recovered", f"{endpoint.config.name} is back up{length}", result.at))
    updated = replace(endpoint, state="up", failures=0)

    limit = endpoint.config.slow_ms
    is_slow = bool(limit and result.latency_ms and result.latency_ms > limit)
    if is_slow == endpoint.slow:
        return replace(updated, slow_checks=0), alerts
    count = endpoint.slow_checks + 1
    if count < SLOW_CHECKS:
        return replace(updated, slow_checks=count), alerts
    kind, text = ("slow", f"is slow: {result.latency_ms:.0f} ms, limit {limit} ms") if is_slow else ("normal", "answers at normal speed again")
    alerts.append(storage.add_alert(endpoint.id, kind, f"{endpoint.config.name} {text}", result.at))
    return replace(updated, slow=is_slow, slow_checks=0), alerts


def deliver(storage: Storage, alert: Alert, webhook_url: str | None, post: Callable[..., requests.Response] = requests.post) -> None:
    """Send an alert to a webhook. The body suits both Discord ('content') and Slack-style ('text') receivers."""
    if not webhook_url:
        return
    body = {"content": alert.message, "text": alert.message, "kind": alert.kind, "allowed_mentions": {"parse": []}}
    try:
        post(webhook_url, json=body, timeout=10, allow_redirects=False).raise_for_status()
        storage.set_delivery(alert.id, "sent")
    except requests.RequestException as exc:
        # The address is a secret, and requests includes it in its messages.
        log.warning("The webhook could not be reached (%s)", type(exc).__name__)
        storage.set_delivery(alert.id, "failed")
