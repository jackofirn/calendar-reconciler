"""The TOML config file."""
from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from .errors import ConfigError
from .model import FIELDS, Item, clean, parse_items, zone
from .sources import read_rows

ALLOWED = {
    "": {"name", "timezone", "default_duration_minutes", "source", "calendar", "safety", "feed"},
    "source": {"type", "path", "query", "columns"},
    "calendar": {"title", "allow_primary"},
    "safety": {"max_delete_share"},
    "feed": {"title", "public_url"},
}


@dataclass(frozen=True)
class Config:
    name: str
    timezone: str
    source_type: str
    source_path: Path
    query: str = "SELECT * FROM items"
    columns: dict = field(default_factory=dict)
    duration_minutes: int = 30
    calendar_title: str = "My items"
    allow_primary: bool = False
    max_delete_share: float = 0.25
    feed_title: str = "My items"
    public_url: str = ""

    def items(self) -> list[Item]:
        rows = read_rows(self.source_type, self.source_path, query=self.query, columns=self.columns)
        return parse_items(rows, timezone=self.timezone, duration_minutes=self.duration_minutes)


def _get(table: dict, key: str, kind: type, default=None):
    value = table.get(key, default)
    if value is None:
        raise ConfigError(f"config: {key} is missing")
    if not isinstance(value, kind) or (kind is not bool and isinstance(value, bool)):
        raise ConfigError(f"config: {key} has the wrong type")
    return value


def load_config(path: Path) -> Config:
    if not path.is_file():
        raise ConfigError(f"no config file at {path}. Make one with: calendar-reconciler init")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"{path}: {e}") from None
    tables = {name: _get(data, name, dict, {}) for name in ALLOWED if name}
    for name, allowed in ALLOWED.items():
        extra = sorted(set(tables[name] if name else data) - allowed)
        if extra:                             # a misspelt safety setting must not be ignored
            raise ConfigError(f"config: unknown setting {', '.join(extra)}{f' in [{name}]' if name else ''}")
    source, calendar, safety, feed = (tables[n] for n in ("source", "calendar", "safety", "feed"))

    name = _get(data, "name", str)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", name):
        raise ConfigError("config: name may hold a-z, 0-9 and dashes, at most 40 characters")
    tz = _get(data, "timezone", str)
    zone(tz)
    share = float(_get(safety, "max_delete_share", (int, float), 0.25))
    if not 0 <= share <= 1:
        raise ConfigError("config: max_delete_share must be between 0 and 1")
    duration = _get(data, "default_duration_minutes", int, 30)
    if duration <= 0:
        raise ConfigError("config: default_duration_minutes must be more than 0")
    columns = _get(source, "columns", dict, {})
    if set(columns) - set(FIELDS) or not all(isinstance(v, str) for v in columns.values()):
        raise ConfigError('config: [source.columns] lines look like: title = "their_column_name"')
    title = clean(_get(calendar, "title", str, "My items")) or "My items"

    public = _get(feed, "public_url", str, "").rstrip("/")
    if public:
        parts = urlsplit(public)
        local = parts.hostname in ("127.0.0.1", "localhost", "::1")
        if not parts.hostname or parts.query or parts.fragment or parts.scheme != "https" and not (
                local and parts.scheme == "http"):
            raise ConfigError("config: public_url must start with https://")
    return Config(
        name=name, timezone=tz, source_type=_get(source, "type", str),
        source_path=(path.parent / Path(_get(source, "path", str)).expanduser()).resolve(),
        query=_get(source, "query", str, "SELECT * FROM items"), columns=columns, duration_minutes=duration,
        calendar_title=title, allow_primary=_get(calendar, "allow_primary", bool, False),
        max_delete_share=share, feed_title=clean(_get(feed, "title", str, title)), public_url=public)
