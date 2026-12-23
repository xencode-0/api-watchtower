"""Settings read from environment variables."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit


class ConfigError(ValueError):
    """An environment variable has an invalid value."""


def _number(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    text = env.get(name, "").strip()
    if not text:
        return default
    if not text.isdigit() or not low <= int(text) <= high:
        raise ConfigError(f"{name} must be a number from {low} to {high}")
    return int(text)


@dataclass(frozen=True)
class Settings:
    database_path: Path = Path("watchtower.db")
    port: int = 5070
    retention_days: int = 30
    max_endpoints: int = 50
    webhook_url: str | None = field(default=None, repr=False)  # the address itself is a secret

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Settings:
        webhook = env.get("WATCHTOWER_WEBHOOK_URL", "").strip()
        if webhook and (urlsplit(webhook).scheme != "https" or not urlsplit(webhook).hostname):
            raise ConfigError("WATCHTOWER_WEBHOOK_URL must start with https://")
        return cls(
            database_path=Path(env.get("WATCHTOWER_DB", "").strip() or "watchtower.db"),
            port=_number(env, "WATCHTOWER_PORT", 5070, 1024, 65535),
            retention_days=_number(env, "WATCHTOWER_RETENTION_DAYS", 30, 1, 365),
            max_endpoints=_number(env, "WATCHTOWER_MAX_ENDPOINTS", 50, 1, 200),
            webhook_url=webhook or None,
        )
