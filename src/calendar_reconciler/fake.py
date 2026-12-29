"""An in-memory stand-in for Google Calendar, for the demo and the tests. It copies the behaviour that matters:
fixed ids stay taken after a delete, versions (etags) change on every write, stale versions are refused."""
from __future__ import annotations

import copy

from .errors import ApiError


class FakeCalendar:
    def __init__(self):
        self.calendars: dict[str, dict] = {"primary": {"id": "primary", "summary": "Primary"}}
        self.events: dict[str, dict[str, dict]] = {"primary": {}}
        self.calls: list[str] = []
        self.faults: list[tuple[str, str, Exception]] = []       # (method, "before" or "after", error), used once
        self._version = 0

    def _enter(self, method: str) -> None:
        self.calls.append(method)
        self._fault(method, "before")

    def _fault(self, method: str, when: str) -> None:
        for fault in self.faults:
            if fault[:2] == (method, when):
                self.faults.remove(fault)
                raise fault[2]

    def _store(self, calendar_id: str, event_id: str, body: dict) -> dict:
        self._version += 1
        event = {**copy.deepcopy(body), "id": event_id, "etag": f'"{self._version}"'}
        event.setdefault("status", "confirmed")
        self.events[calendar_id][event_id] = event
        return copy.deepcopy(event)

    def _event(self, calendar_id: str, event_id: str) -> dict:
        if calendar_id not in self.events or event_id not in self.events[calendar_id]:
            raise ApiError(404, "notFound")
        return self.events[calendar_id][event_id]

    def live(self, calendar_id: str) -> list[dict]:
        return [e for e in self.events[calendar_id].values() if e["status"] != "cancelled"]

    # ---- the client interface ----
    def get_calendar(self, calendar_id):
        self._enter("get_calendar")
        if calendar_id not in self.calendars:
            raise ApiError(404, "notFound")
        return dict(self.calendars[calendar_id])

    def create_calendar(self, body):
        self._enter("create_calendar")
        self._version += 1
        calendar_id = f"fake{self._version}@group.calendar.google.com"
        self.calendars[calendar_id] = {**body, "id": calendar_id}
        self.events[calendar_id] = {}
        self._fault("create_calendar", "after")
        return dict(self.calendars[calendar_id])

    def list_events(self, calendar_id, marker):
        self._enter("list_events")
        key, _, value = marker.partition("=")
        return [copy.deepcopy(e) for e in self.live(calendar_id)
                if (e.get("extendedProperties") or {}).get("private", {}).get(key) == value]

    def get_event(self, calendar_id, event_id):
        self._enter("get_event")
        return copy.deepcopy(self._event(calendar_id, event_id))

    def insert_event(self, calendar_id, body):
        self._enter("insert_event")
        if body["id"] in self.events[calendar_id]:
            raise ApiError(409, "duplicate")
        made = self._store(calendar_id, body["id"], body)
        self._fault("insert_event", "after")
        return made

    def update_event(self, calendar_id, event_id, body, etag):
        self._enter("update_event")
        if etag and self._event(calendar_id, event_id)["etag"] != etag:
            raise ApiError(412, "conditionNotMet")
        self._event(calendar_id, event_id)
        made = self._store(calendar_id, event_id, body)
        self._fault("update_event", "after")
        return made

    def delete_event(self, calendar_id, event_id, etag):
        self._enter("delete_event")
        event = self._event(calendar_id, event_id)
        if event["status"] == "cancelled":
            raise ApiError(410, "deleted")
        if etag and event["etag"] != etag:
            raise ApiError(412, "conditionNotMet")
        self._store(calendar_id, event_id, {**event, "status": "cancelled"})
        self._fault("delete_event", "after")
