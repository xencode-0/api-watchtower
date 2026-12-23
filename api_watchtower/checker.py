"""Sends one request to an endpoint and judges the answer."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Mapping

import requests
from urllib3.exceptions import NameResolutionError

from . import __version__
from .models import CheckResult, EndpointConfig, status_matches

USER_AGENT = f"api-watchtower/{__version__}"
MAX_BODY = 256 * 1024
MAX_RETRY_AFTER = 60 * 60


def _find_cause(error: BaseException, kind: type[BaseException]) -> bool:
    """Look for an error type inside the layers that requests and urllib3 add."""
    seen: list[object] = [error]
    for _ in range(8):
        current = seen[-1]
        if isinstance(current, kind):
            return True
        following = getattr(current, "reason", None) or next((a for a in getattr(current, "args", ()) if isinstance(a, BaseException)), None)
        if following is None:
            return False
        seen.append(following)
    return False


def _retry_after(value: str | None) -> float | None:
    """Seconds the server asks us to wait. Dates are ignored in favour of the normal interval."""
    return min(float(value), MAX_RETRY_AFTER) if value and value.isdigit() else None


def _read_body(response: requests.Response, deadline: float) -> str | None:
    """Read a limited part of the body, or return None when time runs out."""
    body = b""
    for chunk in response.iter_content(8192):
        body += chunk
        if time.monotonic() > deadline:
            return None
        if len(body) >= MAX_BODY:
            break
    return body.decode(response.encoding or "utf-8", "replace")


def check(config: EndpointConfig, env: Mapping[str, str] | None = None, clock: Callable[[], float] = time.time) -> CheckResult:
    """Never raises: every problem becomes a failed result."""
    env = os.environ if env is None else env
    at = clock()
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    if config.token_variable:
        token = env.get(config.token_variable, "").strip()
        if not token:
            return CheckResult(at, False, error="config", detail=f"The variable {config.token_variable} is not set")
        headers["Authorization"] = f"Bearer {token}"

    start = time.monotonic()
    try:
        # Redirects are not followed, so a check never reaches a host that was not entered.
        with requests.Session() as session:
            session.trust_env = False  # do not pick up credentials from .netrc
            with session.request(config.method, config.url, headers=headers, timeout=config.timeout_seconds,
                                 allow_redirects=False, stream=True) as response:
                latency = (time.monotonic() - start) * 1000
                status = response.status_code
                if not status_matches(status, config.expected_status):
                    wait = _retry_after(response.headers.get("Retry-After")) if status in (429, 503) else None
                    return CheckResult(at, False, status, latency, "status", f"Status {status}, expected {config.expected_status}", wait)
                if config.expected_text:
                    body = _read_body(response, start + config.timeout_seconds)
                    if body is None:
                        return CheckResult(at, False, status, None, "timeout", f"The answer took longer than {config.timeout_seconds}s")
                    if config.expected_text not in body:
                        return CheckResult(at, False, status, latency, "content", "The expected text was not in the answer")
                return CheckResult(at, True, status, latency)
    except requests.Timeout:
        return CheckResult(at, False, error="timeout", detail=f"No answer within {config.timeout_seconds}s")
    except requests.exceptions.SSLError:
        return CheckResult(at, False, error="tls", detail="The certificate or secure connection is not valid")
    except requests.ConnectionError as exc:
        if _find_cause(exc, NameResolutionError):
            return CheckResult(at, False, error="dns", detail="The host name could not be found")
        return CheckResult(at, False, error="connection", detail="The connection failed")
    except (requests.RequestException, ValueError):
        return CheckResult(at, False, error="connection", detail="The answer was not valid HTTP")
