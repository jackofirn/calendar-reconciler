"""What is kept between runs, in a folder only the user can read: the Google sign-in, the feed's secret and
a small SQLite file (which calendar is ours, and the version of each event after we last wrote it)."""
from __future__ import annotations

import os
import secrets
import sqlite3
import stat
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

from .errors import ConfigError, ReconcilerError


def data_home() -> Path:
    if custom := os.environ.get("CALENDAR_RECONCILER_HOME"):
        return Path(custom).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base) / "calendar-reconciler"


def private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        path.chmod(0o700)
    return path


def write_private(path: Path, text: str) -> None:
    """Replace the file in one step. mkstemp creates it readable by this user only."""
    fd, temp = tempfile.mkstemp(dir=private_dir(path.parent), prefix=path.name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def read_private(path: Path) -> str | None:
    """The file's text, or None if there is none. Refuses a secret that other users can read."""
    try:
        with path.open(encoding="utf-8") as fh:
            if os.name == "posix" and stat.S_IMODE(os.fstat(fh.fileno()).st_mode) & 0o077:
                raise ConfigError(f"other users can read {path}. Fix it with: chmod 600 '{path}'")
            return fh.read()
    except FileNotFoundError:
        return None


class State:
    def __init__(self, folder: Path):
        self.folder = private_dir(folder)
        self.token_file = folder / "google-token.json"
        self.feed_file = folder / "feed-secret.txt"
        self.db = sqlite3.connect(folder / "state.db", timeout=10)
        self.db.executescript("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);"
                              "CREATE TABLE IF NOT EXISTS written (event_id TEXT PRIMARY KEY, etag TEXT NOT NULL);")

    def close(self) -> None:
        self.db.close()

    def __enter__(self) -> State:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def get(self, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set(self, key: str, value: str | None) -> None:
        with self.db:
            if value is None:
                self.db.execute("DELETE FROM meta WHERE key=?", (key,))
            else:
                self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))

    def link(self, calendar_id: str) -> None:
        """Point at a calendar. What was known about another one's events goes."""
        with self.db:
            if self.get("calendar_id") != calendar_id:
                self.db.execute("DELETE FROM written")
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('calendar_id',?)", (calendar_id,))
            self.db.execute("DELETE FROM meta WHERE key='creating_calendar'")

    def etags(self) -> dict[str, str]:
        return dict(self.db.execute("SELECT event_id, etag FROM written"))

    def wrote(self, event_id: str, etag: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO written VALUES (?,?)", (event_id, etag))

    def removed(self, event_id: str) -> None:
        with self.db:
            self.db.execute("DELETE FROM written WHERE event_id=?", (event_id,))

    def feed_secret(self, *, rotate: bool = False) -> str:
        secret = None if rotate else (read_private(self.feed_file) or "").strip()
        if not secret:
            secret = secrets.token_urlsafe(32)
            write_private(self.feed_file, secret + "\n")
        return secret

    @contextmanager
    def lock(self):
        """One writer at a time, across processes. The system drops the lock if the process dies."""
        with closing(sqlite3.connect(self.folder / "lock.db", timeout=0, isolation_level=None)) as con:
            try:
                con.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError:
                raise ReconcilerError("another run is in progress; try again when it has finished") from None
            yield
