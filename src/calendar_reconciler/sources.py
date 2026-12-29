"""Read the local list from JSON, CSV or SQLite. A list that can't be read is an error, never an empty list."""
from __future__ import annotations

import csv
import json
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from pathlib import Path

from .errors import ConfigError
from .model import FIELDS


def read_rows(kind: str, path: Path, *, query: str = "SELECT * FROM items",
              columns: Mapping[str, str] | None = None) -> list[dict]:
    """`columns` maps a field name to the name the source uses: {"title": "task_name"}."""
    if not path.is_file():
        raise ConfigError(f"item list not found: {path}")
    try:
        if kind == "json":
            rows = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(rows, dict):
                rows = rows.get("items")
            if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
                raise ConfigError(f'{path}: expected a list of items, or {{"items": [...]}}')
        elif kind == "csv":
            with path.open(encoding="utf-8-sig", newline="") as fh:
                reader = csv.DictReader(fh, strict=True)
                rows = list(reader)
            if not reader.fieldnames:
                raise ConfigError(f"{path}: the first line must name the columns")
            for n, row in enumerate(rows, 1):
                if None in row or None in row.values():
                    raise ConfigError(f"{path}: item {n} has a different number of columns than the first line")
        elif kind == "sqlite":
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
                con.row_factory = sqlite3.Row
                rows = [dict(r) for r in con.execute(query)]
        else:
            raise ConfigError(f"source type must be json, csv or sqlite, not {kind!r}")
    except (OSError, ValueError, csv.Error, sqlite3.Error) as e:
        raise ConfigError(f"can't read {path}: {e}") from None

    if columns:
        missing = [c for c in columns.values() if rows and not any(c in r for r in rows)]
        if missing:
            raise ConfigError(f"{path}: no column named {', '.join(missing)}")
        back = {theirs: ours for ours, theirs in columns.items()}
        rows = [{back.get(k, k): v for k, v in r.items() if k in back or k not in columns} for r in rows]
    if kind == "sqlite":                      # a table usually has other columns too
        rows = [{k: v for k, v in r.items() if k in FIELDS} for r in rows]
    return rows
