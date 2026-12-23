"""Endpoints, check results and the rules for valid input."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

MIN_INTERVAL = 30
MAX_INTERVAL = 24 * 60 * 60
TOKEN_PREFIX = "WATCHTOWER_TOKEN_"
STATUS_PATTERN = re.compile(r"^[1-5]\d\d(?:-[1-5]\d\d)?(?:,[1-5]\d\d(?:-[1-5]\d\d)?)*$")
TOKEN_PATTERN = re.compile(rf"^{TOKEN_PREFIX}[A-Z0-9_]{{1,60}}$")


class ValidationError(ValueError):
    """Input that cannot be accepted. The text is shown to the user."""


@dataclass(frozen=True)
class EndpointConfig:
    """What the user decides about an endpoint."""

    name: str
    url: str
    method: str = "GET"
    interval_seconds: int = 60
    timeout_seconds: int = 10
    expected_status: str = "200-299"
    expected_text: str = ""
    slow_ms: int = 0
    failure_threshold: int = 3
    token_variable: str = ""
    enabled: bool = True


@dataclass(frozen=True)
class Endpoint:
    id: int
    config: EndpointConfig
    created_at: float
    state: str = "unknown"  # unknown, up or down
    slow: bool = False
    failures: int = 0
    slow_checks: int = 0

    def to_dict(self) -> dict[str, Any]:
        state = self.state if self.config.enabled else "paused"
        return {"id": self.id, **asdict(self.config), "state": state, "slow": self.slow and state == "up"}


@dataclass(frozen=True)
class CheckResult:
    at: float
    ok: bool
    status: int | None = None
    latency_ms: float | None = None
    error: str | None = None  # timeout, dns, connection, tls, status, content or config
    detail: str = ""
    retry_after: float | None = None


def _text(data: dict[str, Any], key: str, default: str, limit: int) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ValidationError(f"{key} must be text")
    value = value.strip()
    if len(value) > limit:
        raise ValidationError(f"{key} must be at most {limit} characters")
    return value


def _integer(data: dict[str, Any], key: str, default: int, low: int, high: int, label: str) -> int:
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValidationError(f"{label} must be a whole number from {low} to {high}")
    return value


def parse_config(data: Any) -> EndpointConfig:
    """Validate the fields of a new or changed endpoint."""
    if not isinstance(data, dict):
        raise ValidationError("Send a JSON object")
    name = _text(data, "name", "", 80)
    if not name:
        raise ValidationError("Enter a name")
    url = _text(data, "url", "", 2000)
    try:
        parts = urlsplit(url)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname) and (parts.port or 1) > 0
    except ValueError:
        valid = False
    if not valid or re.search(r"\s", url):
        raise ValidationError("Enter a full address that starts with http:// or https://")
    if parts.username is not None or parts.password is not None:
        raise ValidationError("Do not put a user name or password in the address. Use a token variable instead.")
    method = data.get("method", "GET")
    if method not in ("GET", "HEAD"):
        raise ValidationError("Only GET and HEAD can be used, because they do not change anything")
    expected = _text(data, "expected_status", "200-299", 60).replace(" ", "")
    if not STATUS_PATTERN.match(expected):
        raise ValidationError("Expected status must look like 200, 200-299 or 200,204")
    expected_text = _text(data, "expected_text", "", 200)
    if expected_text and method == "HEAD":
        raise ValidationError("HEAD answers have no text to compare. Use GET.")
    token = _text(data, "token_variable", "", 80)
    if token and not TOKEN_PATTERN.match(token):
        raise ValidationError(f"The token variable must start with {TOKEN_PREFIX}, in capital letters")
    if token and parts.scheme != "https" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ValidationError("Tokens are only sent over https://")
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValidationError("enabled must be true or false")
    return EndpointConfig(
        name=name, url=url, method=method, expected_status=expected, expected_text=expected_text, token_variable=token, enabled=enabled,
        interval_seconds=_integer(data, "interval_seconds", 60, MIN_INTERVAL, MAX_INTERVAL, "Interval in seconds"),
        timeout_seconds=_integer(data, "timeout_seconds", 10, 1, 30, "Timeout in seconds"),
        slow_ms=_integer(data, "slow_ms", 0, 0, 30000, "Slow limit in milliseconds"),
        failure_threshold=_integer(data, "failure_threshold", 3, 1, 10, "Failures before an alert"),
    )


def status_matches(status: int, expected: str) -> bool:
    """Compare a status with a rule such as '200-299,304'."""
    for part in expected.split(","):
        low, _, high = part.partition("-")
        if int(low) <= status <= int(high or low):
            return True
    return False
