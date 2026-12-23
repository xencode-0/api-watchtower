"""Turns stored checks into uptime, latency and error figures."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any

from .models import CheckResult

WINDOWS = {"1h": 3600, "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}
BUCKETS = 48


def percentile(values: Sequence[float], share: float) -> float | None:
    """Nearest-rank percentile, so the answer is always a measured value."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


def summarize(checks: Sequence[CheckResult]) -> dict[str, Any]:
    latencies = [c.latency_ms for c in checks if c.ok and c.latency_ms is not None]
    good = sum(c.ok for c in checks)
    return {
        "checks": len(checks),
        "failed": len(checks) - good,
        "uptime": round(100 * good / len(checks), 3) if checks else None,
        "average_ms": round(sum(latencies) / len(latencies), 1) if latencies else None,
        "p50_ms": _round(percentile(latencies, 0.5)),
        "p95_ms": _round(percentile(latencies, 0.95)),
    }


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 1)


def buckets(checks: Sequence[CheckResult], start: float, end: float, count: int = BUCKETS) -> list[dict[str, Any]]:
    """Split a period into equal parts. A part without checks has zero checks and no latency."""
    size = (end - start) / count
    groups: list[list[CheckResult]] = [[] for _ in range(count)]
    for item in checks:
        if start <= item.at <= end:
            groups[min(int((item.at - start) / size), count - 1)].append(item)
    return [{"start": start + index * size, "checks": len(group), "failed": sum(not c.ok for c in group),
             "average_ms": summarize(group)["average_ms"]} for index, group in enumerate(groups)]


def errors(checks: Sequence[CheckResult]) -> list[dict[str, Any]]:
    """Failures grouped by kind and detail, most frequent first."""
    failed = [c for c in checks if not c.ok]
    counts = Counter((c.error or "unknown", c.detail) for c in failed)
    latest = {(c.error or "unknown", c.detail): c.at for c in failed}
    return [{"error": kind, "detail": detail, "count": total, "last_at": latest[(kind, detail)]}
            for (kind, detail), total in counts.most_common(10)]
