"""One item of the local list: parsing, validation, and its Google Calendar form."""
from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from urllib.parse import quote, urlsplit
from zoneinfo import ZoneInfo

from .errors import ConfigError

FIELDS = ("id", "title", "start", "end", "duration_minutes", "timezone", "description", "location",
          "url", "color", "busy", "reminders", "recurrence", "exdates")

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028\u2029]")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_RRULE_KEYS = {"FREQ", "UNTIL", "COUNT", "INTERVAL", "BYDAY", "BYMONTHDAY", "BYYEARDAY", "BYWEEKNO",
               "BYMONTH", "BYSETPOS", "WKST"}


@dataclass(frozen=True)
class Item:
    """A validated item. `start` and `end` are both dates (all day, `end` exclusive) or both
    datetimes that carry `tz`."""
    id: str
    title: str
    start: date | datetime
    end: date | datetime
    tz: str
    description: str = ""
    location: str = ""
    url: str = ""
    color: str = ""
    busy: bool = True
    reminders: tuple[int, ...] = ()
    rrule: str = ""
    exdates: tuple[date | datetime, ...] = ()

    @property
    def all_day(self) -> bool:
        return not isinstance(self.start, datetime)


def clean(value: object, *, multiline: bool = False) -> str:
    """Text without control characters, so it can't break a calendar file or a terminal."""
    text = "" if value is None else str(value).replace("\r\n", "\n").replace("\r", "\n")
    if not multiline:
        text = re.sub(r"[\n\t]+", " ", text)
    return _CONTROL.sub("", text).strip()


def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except Exception:
        raise ConfigError(f"unknown time zone {name!r}; use a name like America/Chicago") from None


def _local(moment: datetime, tz: ZoneInfo) -> datetime:
    """Place a time in `tz`. With no offset it is wall-clock time there. A time that the spring change
    skips moves forward by the gap, and one that happens twice in autumn is the first (RFC 5545)."""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=tz, fold=0)
    return moment.astimezone(timezone.utc).astimezone(tz)


def _when(value: object, tz: ZoneInfo, field: str) -> date | datetime:
    text = clean(value)
    try:
        if _DATE.fullmatch(text):
            found = date.fromisoformat(text)
        else:
            found = _local(datetime.fromisoformat(text), tz).replace(microsecond=0)
        if not 1970 <= found.year <= 2200:
            raise ValueError
        return found
    except (ValueError, OverflowError):
        raise ConfigError(f"{field}: {text!r} is not a date (2027-01-31) or date and time "
                          "(2027-01-31T14:00)") from None


def _whole(value: object, field: str) -> int:
    try:
        number = float(str(value).strip())
        if isinstance(value, bool) or number != int(number):
            raise ValueError
        return int(number)
    except (ValueError, OverflowError):
        raise ConfigError(f"{field}: {value!r} is not a whole number") from None


def _flag(value: object, field: str) -> bool:
    text = str(value).strip().lower()
    if text in ("true", "yes", "1", "1.0"):
        return True
    if text in ("false", "no", "0", "0.0"):
        return False
    raise ConfigError(f"{field}: {value!r} is not true or false")


def _several(value: object) -> list:
    """A list, or text separated by semicolons (CSV and SQLite)."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [part for part in str(value).split(";") if part.strip()]


def _url(value: object) -> str:
    text = clean(value)
    if not text:
        return ""
    try:
        parts = urlsplit(text)
        ok = parts.scheme in ("http", "https") and parts.hostname
    except ValueError:
        ok = False
    if not ok:
        raise ConfigError(f"url: {text!r} is not an http(s) address")
    return quote(text, safe="%/:?#[]@!$&'()*+,;=-._~")


def _rrule(value: object, start: date | datetime, tz: ZoneInfo) -> str:
    text = clean(value).upper().removeprefix("RRULE:").strip(";")
    if not text:
        return ""
    parts: dict[str, str] = {}
    for piece in text.split(";"):
        key, _, val = piece.partition("=")
        if key not in _RRULE_KEYS or key in parts or not re.fullmatch(r"[A-Z0-9,+-]+", val):
            raise ConfigError(f"recurrence: can't use {piece!r}; expected a rule like "
                              "FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20270501")
        parts[key] = val
    if parts.get("FREQ") not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        raise ConfigError("recurrence: FREQ must be DAILY, WEEKLY, MONTHLY or YEARLY")
    if "COUNT" in parts and "UNTIL" in parts:
        raise ConfigError("recurrence: use COUNT or UNTIL, not both")
    if "UNTIL" in parts:
        parts["UNTIL"] = _until(parts["UNTIL"], start, tz)
    return ";".join(f"{k}={v}" for k, v in parts.items())


def _until(text: str, start: date | datetime, tz: ZoneInfo) -> str:
    """The standard wants a plain date for all-day events and UTC for timed ones."""
    try:
        if not isinstance(start, datetime):
            return datetime.strptime(text[:8], "%Y%m%d").strftime("%Y%m%d")
        if re.fullmatch(r"\d{8}", text):              # through the end of that day, local time
            until = datetime.combine(datetime.strptime(text, "%Y%m%d").date(), time(23, 59, 59), tz)
        elif text.endswith("Z"):
            until = datetime.strptime(text, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        else:
            until = datetime.strptime(text, "%Y%m%dT%H%M%S").replace(tzinfo=tz)
        return until.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    except (ValueError, OverflowError):
        raise ConfigError(f"recurrence: UNTIL={text} is not a date like 20270501") from None


def parse_item(raw: Mapping, *, timezone: str, duration_minutes: int = 30) -> Item:
    """Check one item and return it. Raises ConfigError saying what is wrong."""
    unknown = sorted(str(k) for k in raw if k not in FIELDS)
    if unknown:
        raise ConfigError(f"unknown field(s): {', '.join(unknown)}")
    raw = {k: v for k, v in raw.items() if v is not None and v != ""}
    ident, title = clean(raw.get("id")), clean(raw.get("title"))
    if not ident or len(ident) > 200:
        raise ConfigError("id is required (at most 200 characters)")
    if not title:
        raise ConfigError("title is required")
    if "start" not in raw:
        raise ConfigError("start is required")
    tz_name = clean(raw.get("timezone")) or timezone
    tz = zone(tz_name)
    start = _when(raw["start"], tz, "start")
    if "end" in raw and "duration_minutes" in raw:
        raise ConfigError("use end or duration_minutes, not both")

    end: date | datetime
    if isinstance(start, datetime):
        if "end" in raw:
            end = _when(raw["end"], tz, "end")
            if not isinstance(end, datetime):
                raise ConfigError("start has a time, so end needs one too")
        else:
            minutes = _whole(raw.get("duration_minutes", duration_minutes), "duration_minutes")
            if not 0 < minutes <= 60 * 24 * 366:
                raise ConfigError("duration_minutes must be more than 0")
            end = _local(start.astimezone(_UTC) + timedelta(minutes=minutes), tz)
        if end.astimezone(_UTC) <= start.astimezone(_UTC):
            raise ConfigError("end must be after start")
    else:
        if "duration_minutes" in raw:
            raise ConfigError("start has no time, so this is an all-day item: use end, not duration_minutes")
        last = _when(raw.get("end", raw["start"]), tz, "end")
        if isinstance(last, datetime):
            raise ConfigError("start has no time, so end must not have one either")
        if last < start:
            raise ConfigError("end must not be before start")
        end = last + timedelta(days=1)

    color = clean(raw.get("color"))
    if color:
        color = str(_whole(color, "color"))
        if not 1 <= int(color) <= 11:
            raise ConfigError("color must be 1 to 11")
    reminders = sorted({_whole(m, "reminders") for m in _several(raw.get("reminders"))})
    if len(reminders) > 5 or any(not 0 <= m <= 40320 for m in reminders):
        raise ConfigError("reminders: at most 5, each 0 to 40320 minutes before the start")

    rrule = _rrule(raw.get("recurrence"), start, tz)
    exdates = []
    for value in _several(raw.get("exdates")):
        day = _when(value, tz, "exdates")
        if isinstance(start, datetime) and not isinstance(day, datetime):
            day = _local(datetime.combine(day, start.time().replace(fold=0)), tz)
        elif isinstance(day, datetime) and not isinstance(start, datetime):
            raise ConfigError("exdates: an all-day item needs plain dates")
        exdates.append(day)
    if exdates and not rrule:
        raise ConfigError("exdates only makes sense together with recurrence")

    return Item(id=ident, title=title, start=start, end=end, tz=tz_name,
                description=clean(raw.get("description"), multiline=True), location=clean(raw.get("location")),
                url=_url(raw.get("url")), color=color, busy=_flag(raw.get("busy", True), "busy"),
                reminders=tuple(reminders), rrule=rrule, exdates=tuple(sorted(set(exdates))))


_UTC = timezone.utc


def parse_items(rows: Iterable[Mapping], *, timezone: str, duration_minutes: int = 30) -> list[Item]:
    """Check the whole list. One bad row fails all of it: a list with a row missing would delete an event."""
    items: list[Item] = []
    seen: set[str] = set()
    for n, raw in enumerate(rows, 1):
        try:
            if not isinstance(raw, Mapping):
                raise ConfigError("not an object with fields")
            item = parse_item(raw, timezone=timezone, duration_minutes=duration_minutes)
            if item.id in seen:
                raise ConfigError("this id is used twice")
        except ConfigError as e:
            label = clean(raw.get("id")) if isinstance(raw, Mapping) else ""
            raise ConfigError(f"item {n}{f' ({label})' if label else ''}: {e}") from None
        seen.add(item.id)
        items.append(item)
    return items


# ---- the Google Calendar form -----------------------------------------------------------------
SOURCE_KEY, ITEM_KEY, HASH_KEY = "calrec_source", "calrec_item", "calrec_hash"
GENERATIONS = 5


def event_ids(source: str, item_id: str) -> list[str]:
    """The only event ids this tool ever uses for an item, first choice first. Being computed and not
    random, they make a repeated create harmless and prove who made an event."""
    return ["cr" + hashlib.sha256(f"{source}\0{item_id}\0{n}".encode()).hexdigest()[:40]
            for n in range(GENERATIONS)]


def google_body(item: Item, source: str) -> dict:
    """The complete event, with the private marker that says which list and item it belongs to."""
    if isinstance(item.start, datetime):
        start = {"dateTime": item.start.isoformat(), "timeZone": item.tz}
        end = {"dateTime": item.end.isoformat(), "timeZone": item.tz}
    else:
        start, end = {"date": item.start.isoformat()}, {"date": item.end.isoformat()}
    recurrence = []
    if item.rrule:
        recurrence.append(f"RRULE:{item.rrule}")
        if item.exdates and item.all_day:
            recurrence.append("EXDATE;VALUE=DATE:" + ",".join(d.strftime("%Y%m%d") for d in item.exdates))
        elif item.exdates:
            recurrence.append(f"EXDATE;TZID={item.tz}:"
                              + ",".join(d.strftime("%Y%m%dT%H%M%S") for d in item.exdates))
    body: dict = {
        "status": "confirmed",
        "summary": item.title,
        "description": "\n\n".join(x for x in (item.description, item.url) if x),
        "location": item.location,
        "start": start,
        "end": end,
        "recurrence": recurrence,
        "transparency": "opaque" if item.busy else "transparent",
        "reminders": {"useDefault": False,
                      "overrides": [{"method": "popup", "minutes": m} for m in item.reminders]},
    }
    if item.color:
        body["colorId"] = item.color
    digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:32]
    body["extendedProperties"] = {"private": {SOURCE_KEY: source, ITEM_KEY: item.id, HASH_KEY: digest}}
    return body
