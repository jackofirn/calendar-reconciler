import json
import sqlite3
from pathlib import Path

import pytest

from calendar_reconciler import ConfigError, auth, cli
from calendar_reconciler.config import load_config
from calendar_reconciler.fake import FakeCalendar
from calendar_reconciler.sources import read_rows

EXAMPLES = Path(__file__).parent.parent / "examples"


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("CALENDAR_RECONCILER_HOME", str(tmp_path / "home"))
    (tmp_path / "work").mkdir()
    monkeypatch.chdir(tmp_path / "work")
    return tmp_path / "work"


def test_from_init_to_apply(folder, monkeypatch, capsys):
    assert cli.main(["init"]) == 0
    assert cli.main(["init"]) == 2                                      # never overwrites
    assert cli.main([]) == 0                                            # plan is the default
    out = capsys.readouterr().out
    assert "3 to create" in out and "Not connected" in out
    assert cli.main(["apply"]) == 2

    fake = FakeCalendar()
    monkeypatch.setattr(auth, "sign_in", lambda state, *a, **kw: state.token_file.write_text("{}"))
    monkeypatch.setattr(auth, "google_client", lambda state, **kw: fake)
    assert cli.main(["connect"]) == 0
    assert cli.main([]) == 0 and "insert_event" not in fake.calls
    assert cli.main(["apply"]) == 0
    assert "3 created" in capsys.readouterr().out
    Path("items.json").write_text("[]")
    assert cli.main(["plan"]) == 0 and "would refuse" in capsys.readouterr().out
    assert cli.main(["apply"]) == 3
    assert cli.main(["apply", "--allow-deletes", "3"]) == 0
    Path("items.json").unlink()
    assert cli.main(["apply"]) == 2                                     # a missing list is not an empty list
    assert cli.main(["logout"]) == 0


def test_demo(capsys):
    assert cli.main(["demo"]) == 0
    out = capsys.readouterr().out
    assert "Stopped: this would delete 4 of 4" in out and "4 events are still" in out


def test_export_and_feed_url(folder, capsys):
    cli.main(["init"])
    assert cli.main(["export-ics"]) == 0
    assert Path("calendar.ics").read_bytes().count(b"BEGIN:VEVENT") == 3
    capsys.readouterr()
    cli.main(["feed-url"])
    first = capsys.readouterr().out
    cli.main(["feed-url"])
    assert capsys.readouterr().out == first and first.startswith("http://127.0.0.1:8765/feed/")
    cli.main(["feed-url", "--rotate"])
    assert capsys.readouterr().out != first


def test_example_config_loads():
    items = load_config(EXAMPLES / "calendar-reconciler.toml").items()
    assert [i.id for i in items] == ["essay-1", "club", "trip"]
    assert items[0].reminders == (60, 1440) and not items[2].busy


@pytest.mark.parametrize("line, says", [
    ("[safety]\nmax_delete_shar = 0.1", "unknown setting"),
    ("[safety]\nmax_delete_share = 25", "between 0 and 1"),
    ("[calendar]\nallow_primary = 'no'", "wrong type"),
    ("[feed]\npublic_url = 'http://example.com'", "https"),
])
def test_bad_config_is_refused(tmp_path, line, says):
    path = tmp_path / "c.toml"
    path.write_text(f'name = "x"\ntimezone = "UTC"\n[source]\ntype = "json"\npath = "i.json"\n{line}\n')
    with pytest.raises(ConfigError, match=says):
        load_config(path)


def test_sqlite_source_is_read_only_and_can_rename_columns(tmp_path):
    db = tmp_path / "tasks #1.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE tasks (id INTEGER, task_name TEXT, due_at TEXT, done INTEGER)")
    con.executemany("INSERT INTO tasks VALUES (?,?,?,?)", [(1, "A", "2027-01-01", 0), (2, "B", "2027-01-02", 1)])
    con.commit()
    con.close()
    columns = {"title": "task_name", "start": "due_at"}
    rows = read_rows("sqlite", db, query="SELECT * FROM tasks WHERE done = 0", columns=columns)
    assert rows == [{"id": 1, "title": "A", "start": "2027-01-01"}]
    with pytest.raises(ConfigError, match="readonly"):
        read_rows("sqlite", db, query="DELETE FROM tasks")


@pytest.mark.parametrize("kind, text", [
    ("json", '{"other": 1}'), ("json", "[1]"), ("json", ""), ("csv", ""), ("csv", "id,title\na\n"),
    ("csv", "id,title\na,b,c\n"), ("sqlite", "not a database, but long enough to look at"),
])
def test_unreadable_sources_are_errors(tmp_path, kind, text):
    path = tmp_path / "source"
    path.write_text(text)
    with pytest.raises(ConfigError):
        read_rows(kind, path)


def test_one_bad_or_repeated_item_fails_the_whole_list(tmp_path):
    good = {"id": "a", "title": "A", "start": "2027-01-01"}
    config = tmp_path / "c.toml"
    config.write_text('name = "x"\ntimezone = "UTC"\n[source]\ntype = "json"\npath = "i.json"\n')
    for rows, says in (([good, {**good, "id": "b", "start": "?"}], r"item 2 \(b\)"), ([good, good], "used twice")):
        (tmp_path / "i.json").write_text(json.dumps(rows))
        with pytest.raises(ConfigError, match=says):
            load_config(config).items()
