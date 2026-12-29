import http.client
import io
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import icalendar
import pytest
from conftest import make
from dateutil.tz import tzical

from calendar_reconciler import ConfigError, render_ics
from calendar_reconciler.server import feed_path, feed_url, make_server


def parsed(*rows):
    raw = render_ics(make(*rows), name="n", title="T")
    return raw, icalendar.Calendar.from_ical(raw)


def test_text_is_escaped_and_lines_are_folded():
    nasty = "a,b;c\\d \"q\" END:VEVENT\nBEGIN:VEVENT " + "é" * 100
    raw, cal = parsed({"id": "x", "title": "One\r\nATTENDEE:mailto:x@example.com", "start": "2027-01-10",
                       "description": nasty, "url": "https://e.com/?a=1,2;b"})
    assert all(len(line) <= 75 for line in raw.split(b"\r\n"))
    [event] = cal.walk("VEVENT")
    assert event["description"] == nasty
    assert event["summary"] == "One ATTENDEE:mailto:x@example.com" and "attendee" not in event
    assert event["url"] == "https://e.com/?a=1,2;b"


def test_all_day_and_timed_events():
    _, cal = parsed({"id": "d", "title": "D", "start": "2027-03-20", "end": "2027-03-21"},
                    {"id": "t", "title": "T", "start": "2027-07-01T14:00", "reminders": [60], "busy": False})
    day, timed = cal.walk("VEVENT")
    assert day["dtend"].to_ical() == b"20270322"
    assert timed["dtstart"].to_ical() == b"20270701T180000Z"
    assert timed["transp"] == "TRANSPARENT" and timed.walk("VALARM")[0]["trigger"].to_ical() == b"-PT1H"


def test_a_series_keeps_its_local_time_and_brings_the_zone_rules():
    raw, cal = parsed({"id": "s", "title": "S", "start": "2027-03-09T18:30", "exdates": ["2027-03-16"],
                       "recurrence": "FREQ=WEEKLY;UNTIL=20270427"})
    event = cal.walk("VEVENT")[0]
    assert b"DTSTART;TZID=America/New_York:20270309T183000" in raw
    assert b"EXDATE;TZID=America/New_York:20270316T183000" in raw
    assert event["rrule"].to_ical() == b"FREQ=WEEKLY;UNTIL=20270428T035959Z"
    assert len(cal.walk("VTIMEZONE")) == 1


@pytest.mark.parametrize("tz", ["America/New_York", "Europe/Paris", "Australia/Lord_Howe", "Asia/Kolkata"])
def test_zone_rules_agree_with_the_time_zone_database(tz):
    """Read the rules back with another library, which knows only what the file says."""
    raw, _ = parsed({"id": "s", "title": "S", "start": "2027-01-05T18:30", "timezone": tz, "recurrence": "FREQ=DAILY"})
    block = raw.decode()[raw.index(b"BEGIN:VTIMEZONE"):raw.index(b"BEGIN:VEVENT")]
    written, real = tzical(io.StringIO(block)).get(tz), ZoneInfo(tz)
    for year in (2027, 2040):
        for hour in range(0, 366 * 24):
            wall = datetime(year, 1, 1, 0, 45) + timedelta(hours=hour)
            offsets = {wall.replace(tzinfo=real, fold=f).utcoffset() for f in (0, 1)}
            if len(offsets) == 1:                      # skip times that happen twice or never
                assert wall.replace(tzinfo=written).utcoffset() == offsets.pop(), wall


def test_ids_stay_the_same_between_exports():
    uid = lambda *rows: str(parsed(*rows)[1].walk("VEVENT")[0]["uid"])
    assert uid("a") == uid({"id": "a", "title": "renamed", "start": "2027-05-05"}) != uid("b")


@pytest.fixture
def feed():
    box = {"items": make("a"), "error": None}

    def load():
        if box["error"]:
            raise box["error"]
        return box["items"]
    server = make_server("127.0.0.1", 0, secret="s3cret/+ é", load=load, name="n", title="T")
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def get(path, method="GET", **headers):
        con = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        con.request(method, path, headers=headers)
        r = con.getresponse()
        answer = r.status, r.read(), r.headers
        con.close()
        return answer
    yield get, box
    server.shutdown()
    server.server_close()


def test_the_feed_needs_its_secret(feed, capfd):
    get, _ = feed
    path = feed_path("s3cret/+ é")
    assert path == "/feed/s3cret%2F%2B%20%C3%A9/calendar.ics"
    assert feed_url("https://e.com/cal/", "a/b") == "https://e.com/cal/feed/a%2Fb/calendar.ics"
    status, body, headers = get(path)
    assert status == 200 and b"SUMMARY:A" in body and headers["Content-Type"].startswith("text/calendar")
    for wrong in ("/", "/feed//calendar.ics", "/feed/wrong/calendar.ics", path + "x", "/%ff%fe"):
        assert get(wrong)[:2] == (404, b"Not found\n")
    assert get(path, "HEAD")[:2] == (200, b"")
    assert "s3cret" not in "".join(capfd.readouterr())


def test_the_feed_follows_the_list_and_is_never_empty_by_mistake(feed):
    get, box = feed
    path = feed_path("s3cret/+ é")
    tag = get(path)[2]["ETag"]
    assert get(path, **{"If-None-Match": tag})[0] == 304
    box["items"] = make("b")
    status, body, _ = get(path, **{"If-None-Match": tag})
    assert status == 200 and b"SUMMARY:B" in body
    box["error"] = ConfigError("broken /private/path")
    status, body, _ = get(path)
    assert status == 503 and b"private" not in body
