"""Write the list as an iCalendar (.ics) document."""
from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from icalendar import Alarm, Calendar, Event, Timezone, TimezoneDaylight, TimezoneStandard, vRecur

from .model import Item

ZONE_YEARS = 30


@lru_cache(maxsize=64)
def _changes(name: str, year: int) -> tuple[tuple[datetime, timedelta, timedelta, bool, str], ...]:
    """Each clock change of a zone from `year` on: (moment on the old clock, old offset, new offset, is it
    daylight time, abbreviation). The first entry is the state on January 1."""
    tz = ZoneInfo(name)
    day = datetime(year, 1, 1, tzinfo=timezone.utc)
    here = day.astimezone(tz)
    found = [(day.replace(tzinfo=None), here.utcoffset(), here.utcoffset(), bool(here.dst()), here.tzname())]
    for _ in range(ZONE_YEARS * 366):
        low, high = day, day + timedelta(days=1)
        old = low.astimezone(tz).utcoffset()
        if high.astimezone(tz).utcoffset() != old:
            while high - low > timedelta(minutes=1):
                middle = low + timedelta(minutes=(high - low) // timedelta(minutes=2))
                if middle.astimezone(tz).utcoffset() == old:
                    low = middle
                else:
                    high = middle
            new = high.astimezone(tz)
            found.append(((high + old).replace(tzinfo=None), old, new.utcoffset(), bool(new.dst()), new.tzname()))
        day += timedelta(days=1)
    return tuple(found)


def _timezone(name: str, year: int) -> Timezone:
    """The rules of a zone for apps that don't know its name. Written here because the standard wants each
    change on the old clock (02:00 in spring), which icalendar's own generator does not do."""
    zone = Timezone()
    zone.add("tzid", name)
    for moment, old, new, daylight, short in _changes(name, year):
        part = TimezoneDaylight() if daylight else TimezoneStandard()
        part.add("dtstart", moment)
        part.add("tzoffsetfrom", old)
        part.add("tzoffsetto", new)
        part.add("tzname", short)
        zone.add_component(part)
    return zone


def render_ics(items: Sequence[Item], *, name: str, title: str, now: datetime | None = None) -> bytes:
    """`name` goes into the event ids: keep it the same and calendar apps update events in place."""
    cal = Calendar()
    cal.add("prodid", "-//calendar-reconciler//EN")
    cal.add("version", "2.0")
    cal.add("method", "PUBLISH")
    cal.add("x-wr-calname", title)
    zones: dict[str, int] = {}
    for item in items:
        if item.rrule and not item.all_day:
            zones[item.tz] = min(zones.get(item.tz, 9999), item.start.year - 1)
    for tz, year in sorted(zones.items()):
        cal.add_component(_timezone(tz, max(year, 1970)))
    stamp = now or datetime.now(timezone.utc)
    for item in items:
        event = Event()
        event.add("uid", hashlib.sha256(f"{name}\0{item.id}".encode()).hexdigest()[:40]
                  + "@calendar-reconciler.invalid")
        event.add("dtstamp", stamp)
        event.add("summary", item.title)
        start, end = item.start, item.end
        if isinstance(start, datetime) and not item.rrule:
            # One moment needs no time zone rules, and UTC can also say "the second 1:30" on the autumn change.
            start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
        event.add("dtstart", start)
        event.add("dtend", end)
        if item.rrule:
            event.add("rrule", vRecur.from_ical(item.rrule))
            if item.exdates:
                event.add("exdate", list(item.exdates))
        for key in ("description", "location", "url"):
            if getattr(item, key):
                event.add(key, getattr(item, key))
        event.add("transp", "OPAQUE" if item.busy else "TRANSPARENT")
        for minutes in item.reminders:
            alarm = Alarm()
            alarm.add("action", "DISPLAY")
            alarm.add("description", item.title)
            alarm.add("trigger", -timedelta(minutes=minutes))
            event.add_component(alarm)
        cal.add_component(event)
    return cal.to_ical()
