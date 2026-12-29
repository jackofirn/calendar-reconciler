"""The few Calendar API calls this tool makes, behind an interface tests can fake, plus retries."""
from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import Protocol

from .errors import ApiError, AuthError


class CalendarClient(Protocol):
    """Every method raises ApiError when the call fails."""

    def get_calendar(self, calendar_id: str) -> dict: ...
    def create_calendar(self, body: dict) -> dict: ...
    def list_events(self, calendar_id: str, marker: str) -> list[dict]: ...
    def get_event(self, calendar_id: str, event_id: str) -> dict: ...
    def insert_event(self, calendar_id: str, body: dict) -> dict: ...
    def update_event(self, calendar_id: str, event_id: str, body: dict, etag: str) -> dict: ...
    def delete_event(self, calendar_id: str, event_id: str, etag: str) -> None: ...


class Retrying:
    """Waits and repeats calls that failed for a passing reason: 1, 2, 4... seconds, or what Google asks for."""

    def __init__(self, client: CalendarClient, *, attempts: int = 6, sleep: Callable[[float], None] = time.sleep):
        self._client, self._attempts, self._sleep = client, attempts, sleep

    def __getattr__(self, name: str):
        method = getattr(self._client, name)

        def call(*args, **kwargs):
            for attempt in range(1, self._attempts + 1):
                try:
                    return method(*args, **kwargs)
                except ApiError as e:
                    # Repeating a calendar create that may have worked could leave two calendars. Events are
                    # safe to repeat, because their ids are fixed.
                    again = e.rate_limited if name == "create_calendar" else e.temporary
                    if not again or attempt == self._attempts:
                        raise
                    wait = max(min(2 ** (attempt - 1), 32), e.retry_after or 0)
                    self._sleep(min(wait, 120) + random.random())
        return call


class GoogleClient:
    """The real thing, over google-api-python-client."""

    def __init__(self, service):
        self._svc = service

    @staticmethod
    def _run(request, etag: str = ""):
        import httplib2
        from google.auth.exceptions import RefreshError, TransportError
        from googleapiclient.errors import HttpError
        if etag:                              # only if nobody changed it since we read it
            request.headers["If-Match"] = etag
        try:
            return request.execute(num_retries=0)
        except HttpError as e:
            details = e.error_details if isinstance(e.error_details, list) else []
            reason = next((d["reason"] for d in details if isinstance(d, dict) and d.get("reason")), "")
            retry_after = str(e.resp.get("retry-after", ""))
            raise ApiError(int(e.resp.status), reason, str(e.reason or ""),
                           float(retry_after) if retry_after.isdigit() else None) from None
        except RefreshError:
            raise AuthError("Google no longer accepts the saved sign-in. "
                            "Run: calendar-reconciler connect --sign-in") from None
        except (OSError, TransportError, httplib2.HttpLib2Error) as e:
            raise ApiError(0, type(e).__name__) from None

    def get_calendar(self, calendar_id):
        return self._run(self._svc.calendars().get(calendarId=calendar_id))

    def create_calendar(self, body):
        return self._run(self._svc.calendars().insert(body=body))

    def list_events(self, calendar_id, marker):
        events, page = [], None
        while True:
            got = self._run(self._svc.events().list(
                calendarId=calendar_id, privateExtendedProperty=marker, singleEvents=False,
                showDeleted=False, maxResults=2500, pageToken=page))
            events += got.get("items", [])
            page = got.get("nextPageToken")
            if not page:
                return events

    def get_event(self, calendar_id, event_id):
        return self._run(self._svc.events().get(calendarId=calendar_id, eventId=event_id))

    def insert_event(self, calendar_id, body):
        return self._run(self._svc.events().insert(calendarId=calendar_id, body=body, sendUpdates="none"))

    def update_event(self, calendar_id, event_id, body, etag):
        return self._run(self._svc.events().update(
            calendarId=calendar_id, eventId=event_id, body=body, sendUpdates="none"), etag)

    def delete_event(self, calendar_id, event_id, etag):
        self._run(self._svc.events().delete(
            calendarId=calendar_id, eventId=event_id, sendUpdates="none"), etag)
