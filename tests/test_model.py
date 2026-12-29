from datetime import timezone

import pytest

from calendar_reconciler import ConfigError, parse_item
from calendar_reconciler.model import GENERATIONS, event_ids, google_body


def item(tz="America/New_York", **kw):
    return parse_item({"id": "x", "title": "X", **kw}, timezone=tz)


def utc(moment):
    return moment.astimezone(timezone.utc).strftime("%m-%d %H:%M")


def test_timed_item_as_google_wants_it():
    body = google_body(item(start="2027-07-01T14:00", duration_minutes=45, reminders=[10], url="https://e.com/a b"), "s")
    assert body["start"] == {"dateTime": "2027-07-01T14:00:00-04:00", "timeZone": "America/New_York"}
    assert body["end"]["dateTime"] == "2027-07-01T14:45:00-04:00"
    assert body["reminders"] == {"useDefault": False, "overrides": [{"method": "popup", "minutes": 10}]}
    assert body["description"] == "https://e.com/a%20b"
    assert "attendees" not in body


def test_all_day_end_is_inclusive_in_the_list_and_exclusive_on_google():
    body = google_body(item(start="2027-03-20", end="2027-03-21"), "s")
    assert (body["start"], body["end"]) == ({"date": "2027-03-20"}, {"date": "2027-03-22"})
    assert google_body(item(start="2027-12-31"), "s")["end"] == {"date": "2028-01-01"}


def test_time_skipped_in_spring_moves_forward():
    i = item(start="2027-03-14T02:30", duration_minutes=60)
    assert i.start.isoformat() == "2027-03-14T03:30:00-04:00"
    assert i.end.isoformat() == "2027-03-14T04:30:00-04:00"


def test_time_repeated_in_autumn_is_the_first_unless_an_offset_says_otherwise():
    assert utc(item(start="2027-11-07T01:30").start) == "11-07 05:30"
    assert utc(item(start="2027-11-07T01:30-05:00").start) == "11-07 06:30"


def test_duration_is_real_time_across_a_clock_change():
    i = item(start="2027-03-14T01:30", duration_minutes=60)
    assert i.end.isoformat() == "2027-03-14T03:30:00-04:00"
    # 1:30 to the second 1:15 is 45 minutes, though the clock runs backwards
    i = item(start="2027-11-07T01:30-04:00", end="2027-11-07T01:15-05:00")
    assert i.end.timestamp() - i.start.timestamp() == 45 * 60


def test_offsets_convert_to_the_items_zone():
    assert item(start="2027-01-10T15:00Z").start.isoformat() == "2027-01-10T10:00:00-05:00"
    assert item(start="2027-01-10T10:00", timezone="Asia/Tokyo").start.isoformat() == "2027-01-10T10:00:00+09:00"


def test_recurrence_end_and_skipped_dates():
    i = item(start="2027-01-19T18:30", recurrence="rrule:freq=weekly;byday=tu;until=20270427", exdates="2027-03-16; 2027-03-23")
    assert i.rrule == "FREQ=WEEKLY;BYDAY=TU;UNTIL=20270428T035959Z"           # end of Apr 27 in New York
    assert google_body(i, "s")["recurrence"][1] == "EXDATE;TZID=America/New_York:20270316T183000,20270323T183000"
    i = item(start="2027-01-19", recurrence="FREQ=DAILY;UNTIL=20270201T120000Z", exdates=["2027-01-20"])
    assert google_body(i, "s")["recurrence"] == ["RRULE:FREQ=DAILY;UNTIL=20270201", "EXDATE;VALUE=DATE:20270120"]


@pytest.mark.parametrize("bad, says", [
    ({"start": "2027-02-30"}, "not a date"),
    ({"start": "tomorrow"}, "not a date"),
    ({"start": "9999-12-31"}, "not a date"),
    ({}, "start is required"),
    ({"start": "2027-01-01", "end": "2027-01-01T10:00"}, "must not have one"),
    ({"start": "2027-01-01T10:00", "end": "2027-01-01T09:00"}, "after start"),
    ({"start": "2027-01-01T10:00", "end": "2027-01-01T11:00", "duration_minutes": 5}, "not both"),
    ({"start": "2027-01-01T10:00", "duration_minutes": "nan"}, "whole number"),
    ({"start": "2027-01-01", "url": "javascript:alert(1)"}, "http"),
    ({"start": "2027-01-01", "color": 12}, "1 to 11"),
    ({"start": "2027-01-01", "busy": "maybe"}, "true or false"),
    ({"start": "2027-01-01", "reminder": 5}, "unknown field"),
    ({"start": "2027-01-01", "timezone": "Mars/Base"}, "time zone"),
    ({"start": "2027-01-01", "recurrence": "FREQ=HOURLY"}, "FREQ"),
    ({"start": "2027-01-01", "recurrence": "FREQ=DAILY;COUNT=2;UNTIL=20270201"}, "not both"),
    ({"start": "2027-01-01", "recurrence": "FREQ=DAILY\nATTENDEE:x"}, "can't use"),
    ({"start": "2027-01-01", "exdates": "2027-01-02"}, "together with recurrence"),
])
def test_bad_items_are_explained(bad, says):
    with pytest.raises(ConfigError, match=says):
        item(**bad)


def test_event_ids_are_valid_for_google_and_differ_per_list():
    ids = event_ids("a", "Ünïcode id") + event_ids("b", "Ünïcode id")
    assert len(set(ids)) == 2 * GENERATIONS
    assert all(set(i) <= set("0123456789abcdefghijklmnopqrstuv") and 5 <= len(i) <= 1024 for i in ids)
