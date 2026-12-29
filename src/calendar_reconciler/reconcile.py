"""Compare the local list with the calendar, then create, update and delete events until they match."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from .client import CalendarClient
from .errors import ApiError, ReconcilerError, SafetyStop
from .model import HASH_KEY, ITEM_KEY, SOURCE_KEY, Item, clean, event_ids, google_body
from .state import State

# Google gives calendars made in addition to the primary one an address like this. The primary calendar's
# is "primary" or an email address.
SECONDARY = "@group.calendar.google.com"


@dataclass(frozen=True)
class Action:
    kind: str                 # "create", "update" or "delete"
    item_id: str
    title: str
    why: str
    body: dict | None = None
    event: dict | None = None


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    unchanged: int = 0
    managed: int = 0          # events on the calendar that are ours
    notes: list[str] = field(default_factory=list)
    verified: dict[str, str] = field(default_factory=dict)      # unchanged event id -> its version

    def of(self, kind: str) -> list[Action]:
        return [a for a in self.actions if a.kind == kind]


@dataclass
class Result:
    created: int = 0
    updated: int = 0
    deleted: int = 0
    unchanged: int = 0
    errors: list[str] = field(default_factory=list)


def private(event: dict) -> dict:
    return (event.get("extendedProperties") or {}).get("private") or {}


def is_ours(event: dict, source: str) -> bool:
    """Made by this tool for this list: it carries the marker, AND its id is one only this tool would have
    chosen. A copy a person made in Google can keep the marker, but gets a random id."""
    marks = private(event)
    return (marks.get(SOURCE_KEY) == source and not event.get("recurringEventId")
            and event.get("id") in event_ids(source, marks.get(ITEM_KEY, "")))


def same_content(event: dict, body: dict) -> bool:
    """Does the event on Google say what we would write? Forgives the ways Google rewrites values."""
    def moment(value: dict | None):
        value = value or {}
        if "dateTime" in value:
            return datetime.fromisoformat(value["dateTime"]).timestamp(), value.get("timeZone")
        return value.get("date")

    def popups(value: dict):
        rem = value.get("reminders") or {}
        return bool(rem.get("useDefault")), sorted((r["method"], r["minutes"]) for r in rem.get("overrides") or [])

    def text(value: dict, key: str) -> str:
        return (value.get(key) or "").replace("\r\n", "\n").strip()

    return (all(text(event, k) == text(body, k) for k in ("summary", "description", "location", "colorId"))
            and all(moment(event.get(k)) == moment(body.get(k)) for k in ("start", "end"))
            and (event.get("transparency") or "opaque") == body["transparency"]
            and sorted(event.get("recurrence") or []) == sorted(body["recurrence"])
            and popups(event) == popups(body))


def make_plan(items: Sequence[Item], events: Sequence[dict], source: str, etags: dict[str, str]) -> Plan:
    """Work out the changes. No calls, no writes."""
    plan = Plan()
    ours: dict[str, list[dict]] = {}
    copies = 0
    for event in events:
        if event.get("status") == "cancelled" or event.get("recurringEventId"):
            continue                          # single occurrences of a series belong to their series
        if is_ours(event, source):
            ours.setdefault(private(event)[ITEM_KEY], []).append(event)
            plan.managed += 1
        elif private(event).get(SOURCE_KEY) == source:
            copies += 1
    if copies:
        plan.notes.append(f"{copies} event(s) look like copies made by hand in Google; they are left alone")

    creates, updates, deletes = [], [], []
    for item in items:
        body = google_body(item, source)
        found = ours.pop(item.id, [])
        if not found:
            creates.append(Action("create", item.id, item.title, "not on the calendar", body))
            continue
        found.sort(key=lambda e: event_ids(source, item.id).index(e["id"]))
        event, *extra = found
        for other in extra:
            deletes.append(Action("delete", item.id, item.title, "second event for one item", event=other))
        if private(event).get(HASH_KEY) != private(body)[HASH_KEY]:
            updates.append(Action("update", item.id, item.title, "changed in the list", body, event))
        elif etags.get(event["id"]) == event.get("etag") or same_content(event, body):
            plan.unchanged += 1
            plan.verified[event["id"]] = event.get("etag", "")
        else:
            updates.append(Action("update", item.id, item.title, "changed in Google", body, event))
    for item_id, found in ours.items():
        for event in found:
            deletes.append(Action("delete", item_id, clean(event.get("summary")) or "(no title)",
                                  "not in the list", event=event))
    plan.actions = creates + updates + deletes          # deletes last: a run that stops early loses nothing
    return plan


class Reconciler:
    """`client` should be wrapped in client.Retrying for real use."""

    def __init__(self, client: CalendarClient, state: State, source: str, *, allow_primary: bool = False,
                 max_delete_share: float = 0.25):
        self.client, self.state, self.source = client, state, source
        self.allow_primary, self.max_delete_share = allow_primary, max_delete_share

    # ---- which calendar ----
    @property
    def _mark(self) -> str:
        return f"[calendar-reconciler:{self.source}]"

    def _check_calendar(self, calendar_id: str) -> None:
        """The calendar must be one made by this tool for this list, unless the user opted into the primary."""
        if calendar_id == "primary":
            if not self.allow_primary:
                raise SafetyStop("refusing to touch your primary calendar. "
                                 "Set allow_primary = true under [calendar] if you really want that")
            return
        if not calendar_id.endswith(SECONDARY):
            raise SafetyStop("that is not the id of a separate calendar (they end in "
                             f"{SECONDARY}). For your main calendar use the word: primary")
        if self.allow_primary:
            raise SafetyStop("allow_primary = true is set, but a separate calendar is linked. "
                             "Remove the setting, or run: connect --calendar-id primary")
        try:
            calendar = self.client.get_calendar(calendar_id)
        except ApiError as e:
            if e.gone:
                raise ReconcilerError("the linked calendar was not found: deleted, or in another Google account. "
                                      "To start a new one: calendar-reconciler connect --new-calendar") from None
            raise
        if self._mark not in (calendar.get("description") or ""):
            raise SafetyStop("refusing: that calendar's description does not contain "
                             f"{self._mark}, so this tool did not make it for this list")

    def connect(self, *, title: str, timezone: str, calendar_id: str | None = None, new: bool = False) -> str:
        """Link a calendar, creating the dedicated one the first time. Returns its id."""
        with self.state.lock():
            known = self.state.get("calendar_id")
            if calendar_id is None and not new:
                if known:
                    calendar_id = known
                elif self.allow_primary:
                    calendar_id = "primary"
            if calendar_id is not None:
                self._check_calendar(calendar_id)
                self.state.link(calendar_id)
                return calendar_id
            if self.allow_primary:
                raise SafetyStop("allow_primary = true is set, so no separate calendar is created")
            if self.state.get("creating_calendar") and not new:
                raise ReconcilerError(
                    f"an earlier run stopped while creating the calendar. Look for {title!r} in Google Calendar. "
                    "If it is there, copy its Calendar ID from its settings and run: connect --calendar-id ID. "
                    "If not, run: connect --new-calendar")
            # Written down first: if we die before the answer is saved, the next run asks and doesn't make another.
            self.state.set("creating_calendar", "1")
            try:
                made = self.client.create_calendar({
                    "summary": title, "timeZone": timezone,
                    "description": f"Kept in step with a local list; edits here are overwritten. "
                                   f"Keep this line: {self._mark}"})
            except ApiError as e:
                if not e.temporary or e.rate_limited:
                    self.state.set("creating_calendar", None)       # a definite no: nothing was made
                raise
            self.state.link(made["id"])
            return made["id"]

    def _calendar(self) -> str:
        calendar_id = self.state.get("calendar_id")
        if not calendar_id:
            raise ReconcilerError("no calendar is linked yet. Run: calendar-reconciler connect")
        self._check_calendar(calendar_id)
        return calendar_id

    # ---- plan and apply ----
    def plan(self, items: Sequence[Item]) -> Plan:
        """What apply() would do. Only reads."""
        return self._plan(items, self._calendar())

    def _plan(self, items: Sequence[Item], calendar_id: str) -> Plan:
        events = self.client.list_events(calendar_id, f"{SOURCE_KEY}={self.source}")
        return make_plan(items, events, self.source, self.state.etags())

    def delete_warning(self, plan: Plan) -> str | None:
        """Why this plan deletes too much, or None if it's within the limit."""
        deletes = len(plan.of("delete"))
        if deletes and deletes > self.max_delete_share * plan.managed:
            return (f"this would delete {deletes} of {plan.managed} events, more than the "
                    f"{self.max_delete_share:.0%} limit (max_delete_share)")
        return None

    def apply(self, items: Sequence[Item], *, allow_deletes: int = 0,
              report: Callable[[str], None] = lambda line: None) -> Result:
        """Make the calendar match. The plan is worked out again here, so it is never stale."""
        with self.state.lock():
            calendar_id = self._calendar()
            plan = self._plan(items, calendar_id)
            warning = self.delete_warning(plan)
            if warning and len(plan.of("delete")) > allow_deletes:
                raise SafetyStop(f"{warning}. Nothing was changed. If it is right, run: "
                                 f"apply --allow-deletes {len(plan.of('delete'))}")
            result = Result(unchanged=plan.unchanged)
            for event_id, etag in plan.verified.items():
                self.state.wrote(event_id, etag)
            steps = {"create": self._create, "update": self._update, "delete": self._delete}
            for action in plan.actions:
                try:
                    steps[action.kind](calendar_id, action)
                except ApiError as e:
                    result.errors.append(f"{action.kind} {action.title!r}: {e}")
                    if e.temporary or e.status == 401 or e.reason == "quotaExceeded":
                        result.errors.append("stopped early; run apply again later to finish")
                        break
                    continue
                done = {"create": "created", "update": "updated", "delete": "deleted"}[action.kind]
                setattr(result, done, getattr(result, done) + 1)
                report(f"{done} {action.title}")
            return result

    def _create(self, calendar_id: str, action: Action) -> None:
        for event_id in event_ids(self.source, action.item_id):
            try:
                made = self.client.insert_event(calendar_id, {**action.body, "id": event_id})
            except ApiError as e:
                if e.status != 409:
                    raise
                made = self._take_over(calendar_id, event_id, action.body)
                if made is None:
                    continue
            self.state.wrote(event_id, made.get("etag", ""))
            return
        raise ApiError(409, "duplicate", "every id reserved for this item is used up")

    def _take_over(self, calendar_id: str, event_id: str, body: dict) -> dict | None:
        """The id exists already: an earlier create whose answer never arrived, or an event deleted by hand
        (Google keeps those ids). Bring it up to date; None if Google won't let us."""
        try:
            there = self.client.get_event(calendar_id, event_id)
            if there.get("status") != "cancelled" and not is_ours(there, self.source):
                return None                   # not provably ours: leave it, use the next id
            return self.client.update_event(calendar_id, event_id, body, there.get("etag", ""))
        except ApiError as e:
            if e.gone:
                return None
            raise

    def _fresh(self, calendar_id: str, event_id: str) -> dict | None:
        """The event as it is now, if it still exists and is still ours."""
        try:
            event = self.client.get_event(calendar_id, event_id)
        except ApiError as e:
            if e.gone:
                return None
            raise
        if event.get("status") == "cancelled":
            return None
        if not is_ours(event, self.source):
            raise ApiError(412, "conditionNotMet", "the event lost its marker, so it is left alone")
        return event

    def _update(self, calendar_id: str, action: Action) -> None:
        event = action.event
        for attempt in (1, 2):
            try:
                made = self.client.update_event(calendar_id, event["id"], action.body, event.get("etag", ""))
                self.state.wrote(event["id"], made.get("etag", ""))
                return
            except ApiError as e:
                if e.gone:                    # deleted by hand a moment ago
                    return self._create(calendar_id, action)
                if e.status != 412 or attempt == 2:
                    raise
            event = self._fresh(calendar_id, event["id"])       # changed since we read it
            if event is None:
                return self._create(calendar_id, action)

    def _delete(self, calendar_id: str, action: Action) -> None:
        event = action.event
        for attempt in (1, 2):
            try:
                self.client.delete_event(calendar_id, event["id"], event.get("etag", ""))
                break
            except ApiError as e:
                if e.gone:
                    break
                if e.status != 412 or attempt == 2:
                    raise
            event = self._fresh(calendar_id, event["id"])
            if event is None:
                break
        self.state.removed(action.event["id"])
