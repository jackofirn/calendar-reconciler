import pytest
from conftest import TZ, World, make

from calendar_reconciler import ApiError, Reconciler, ReconcilerError, SafetyStop
from calendar_reconciler.client import Retrying


class Crash(BaseException):
    """The process dies here."""


def edit(world, summary, **changes):
    """Someone changes an event in Google."""
    event = next(e for e in world.fake.live(world.cal) if e["summary"] == summary)
    return world.fake._store(world.cal, event["id"], {**event, **changes})


def test_create_update_delete_and_then_nothing(world):
    r = world.rec.apply(make("a", "b", "c", "d"))
    assert (r.created, world.live()) == (4, ["A", "B", "C", "D"])
    r = world.rec.apply(make("a", "b", {"id": "c", "title": "C2", "start": "2027-01-10"}))
    assert (r.created, r.updated, r.deleted, r.unchanged) == (0, 1, 1, 2)
    assert world.live() == ["A", "B", "C2"]
    world.fake.calls.clear()
    assert world.rec.apply(make("a", "b", {"id": "c", "title": "C2", "start": "2027-01-10"})).unchanged == 3
    assert world.writes() == []


def test_plan_never_writes(world):
    world.rec.apply(make("a", "b"))
    world.fake.calls.clear()
    before = world.state.etags()
    plan = world.rec.plan(make("b", "c"))
    assert [(a.kind, a.item_id) for a in plan.actions] == [("create", "c"), ("delete", "a")]
    assert world.writes() == [] and world.state.etags() == before


# ---- only its own events ----
def test_other_events_on_the_calendar_are_never_touched(world):
    world.rec.apply(make("a"))
    mine = world.fake.live(world.cal)[0]
    marks = mine["extendedProperties"]["private"]
    others = {
        "plain": {"summary": "plain"},
        "otherlist": {**mine, "summary": "other", "extendedProperties": {"private": {**marks, "calrec_source": "x"}}},
        # right marker, but an id this tool would not have chosen
        "copy": {**mine, "summary": "copy"},
        "forged": {**mine, "summary": "forged",
                   "extendedProperties": {"private": {**marks, "calrec_item": "gone"}}},
    }
    for event_id, body in others.items():
        world.fake._store(world.cal, event_id, body)
    plan = world.rec.plan(make("a"))
    assert plan.actions == [] and "2 event(s)" in plan.notes[0]
    world.rec.apply(make("b"), allow_deletes=1)
    assert world.live() == ["B", "copy", "forged", "other", "plain"]


def test_an_id_taken_by_a_foreign_event_is_left_alone(world):
    from calendar_reconciler.model import event_ids
    first, second = event_ids("test", "a")[:2]
    world.fake._store(world.cal, first, {"summary": "not ours"})
    world.rec.apply(make("a"))
    assert world.fake.events[world.cal][first]["summary"] == "not ours"
    assert world.fake.events[world.cal][second]["summary"] == "A"


def test_edited_occurrences_of_a_series_are_not_duplicates(world):
    items = make({"id": "s", "title": "S", "start": "2027-01-10T10:00", "recurrence": "FREQ=DAILY;COUNT=5"}, "a")
    world.rec.apply(items)
    series = next(e for e in world.fake.live(world.cal) if e["summary"] == "S")
    world.fake._store(world.cal, series["id"] + "_20270111T150000Z", {**series, "recurringEventId": series["id"]})
    assert world.rec.plan(items).actions == []


# ---- which calendar ----
@pytest.mark.parametrize("calendar_id", ["primary", "someone@example.com"])
def test_refuses_the_primary_calendar(world, calendar_id):
    with pytest.raises(SafetyStop):
        world.rec.connect(title="T", timezone=TZ, calendar_id=calendar_id)
    world.state.set("calendar_id", calendar_id)              # even if the state file says so
    with pytest.raises(SafetyStop):
        world.rec.apply(make("a"))
    assert world.writes() == []


def test_primary_only_when_asked_for(world):
    rec = Reconciler(world.fake, world.state, "test", allow_primary=True)
    with pytest.raises(SafetyStop):                          # the separate calendar is still linked
        rec.apply(make("a"))
    rec.connect(title="T", timezone=TZ, calendar_id="primary")
    world.fake._store("primary", "birthday", {"summary": "Birthday"})
    rec.apply(make("a"))
    rec.apply([], allow_deletes=1)
    assert [e["summary"] for e in world.fake.live("primary")] == ["Birthday"]


def test_refuses_a_calendar_it_did_not_make(world):
    world.fake.calendars["team@group.calendar.google.com"] = {"description": "Team"}
    with pytest.raises(SafetyStop, match="did not make it"):
        world.rec.connect(title="T", timezone=TZ, calendar_id="team@group.calendar.google.com")


def test_calendar_deleted_in_google_is_not_silently_remade(world):
    del world.fake.calendars[world.cal]
    with pytest.raises(ReconcilerError, match="--new-calendar"):
        world.rec.apply(make("a"))
    assert world.writes() == []
    new = world.rec.connect(title="T", timezone=TZ, new=True)
    assert world.rec.apply(make("a")).created == 1 and new != world.cal


# ---- too many deletes ----
def test_stops_before_a_mass_delete(world):
    world.rec.apply(make(*"abcdefgh"))
    world.fake.calls.clear()
    for items, deletes in (([], 8), (make(*"abcde", "new"), 3)):
        with pytest.raises(SafetyStop, match=f"--allow-deletes {deletes}"):
            world.rec.apply(items)
    assert world.writes() == []                              # not even the create
    with pytest.raises(SafetyStop):
        world.rec.apply(make(*"abcde"), allow_deletes=2)
    assert world.rec.apply(make(*"abcde"), allow_deletes=3).deleted == 3
    assert world.rec.apply(make(*"abcd")).deleted == 1       # 1 of 5 is under a quarter


# ---- crashes ----
@pytest.mark.parametrize("method, when", [(m, w) for m in ("insert_event", "update_event", "delete_event")
                                          for w in ("before", "after")])
def test_a_crash_around_any_call_leaves_no_duplicates(world, method, when):
    old = make(*"abcde")
    new = make({"id": "a", "title": "A2", "start": "2027-01-10"}, *"bcd", "f")
    world.rec.apply(old)
    world.fake.faults.append((method, when, Crash()))
    with pytest.raises(Crash):
        world.rec.apply(new)
    world.rec.apply(new)
    assert world.live() == ["A2", "B", "C", "D", "F"]
    assert world.rec.plan(new).actions == []


def test_losing_the_state_file_makes_no_duplicates(tmp_path):
    w = World(tmp_path / "one")
    w.rec.apply(make("a", "b"))
    from calendar_reconciler.state import State
    with State(tmp_path / "two") as state:
        rec = Reconciler(w.fake, state, "test")
        rec.connect(title="T", timezone=TZ, calendar_id=w.cal)
        r = rec.apply(make("a", "b"))
    assert (r.unchanged, w.live()) == (2, ["A", "B"])
    w.state.close()


def test_a_crash_while_creating_the_calendar_asks_first(tmp_path):
    from calendar_reconciler.fake import FakeCalendar
    from calendar_reconciler.state import State
    fake = FakeCalendar()
    fake.faults.append(("create_calendar", "after", Crash()))
    with State(tmp_path / "s") as state:
        rec = Reconciler(fake, state, "test")
        with pytest.raises(Crash):
            rec.connect(title="T", timezone=TZ)
        with pytest.raises(ReconcilerError, match="--calendar-id"):
            rec.connect(title="T", timezone=TZ)
        made = next(c for c in fake.calendars if c != "primary")
        assert rec.connect(title="T", timezone=TZ, calendar_id=made) == made
        assert rec.connect(title="T", timezone=TZ) == made
    assert len(fake.calendars) == 2


# ---- changes made in Google ----
def test_event_deleted_by_hand_comes_back_once(world):
    world.rec.apply(make("a", "b"))
    event = next(e for e in world.fake.live(world.cal) if e["summary"] == "A")
    world.fake.delete_event(world.cal, event["id"], "")
    assert world.rec.apply(make("a", "b")).created == 1
    assert world.live() == ["A", "B"]
    assert world.rec.plan(make("a", "b")).actions == []


def test_when_google_wont_revive_the_id_the_next_one_is_used(world):
    world.rec.apply(make("a"))
    world.fake.delete_event(world.cal, world.fake.live(world.cal)[0]["id"], "")
    world.fake.faults.append(("update_event", "before", ApiError(404)))
    world.rec.apply(make("a"))
    assert world.live() == ["A"]
    assert world.rec.plan(make("a")).actions == []


def test_edit_by_hand_is_put_back(world):
    world.rec.apply(make("a"))
    edit(world, "A", location="elsewhere")
    assert world.rec.plan(make("a")).actions[0].why == "changed in Google"
    world.rec.apply(make("a"))
    assert world.fake.live(world.cal)[0]["location"] == ""


def test_a_new_version_with_the_same_content_is_no_change(world):
    world.rec.apply(make("a"))
    edit(world, "A", start={"dateTime": "2027-01-10T15:00:00Z", "timeZone": TZ})       # the same moment
    assert world.rec.plan(make("a")).actions == []


@pytest.mark.parametrize("method", ["update_event", "delete_event"])
def test_an_edit_between_reading_and_writing(world, method):
    world.rec.apply(make(*"abcd"))
    real = getattr(world.fake, method)

    def racing(calendar_id, event_id, *rest):
        setattr(world.fake, method, real)
        event = world.fake.events[calendar_id][event_id]
        world.fake._store(calendar_id, event_id, {**event, "location": "moved"})
        return real(calendar_id, event_id, *rest)
    setattr(world.fake, method, racing)
    r = world.rec.apply(make({"id": "a", "title": "A2", "start": "2027-01-10"}, "b", "c"))
    assert (r.updated, r.deleted, r.errors, world.live()) == (1, 1, [], ["A2", "B", "C"])


# ---- trouble on Google's side ----
def test_rate_limits_are_waited_out(world):
    waits = []
    world.rec.client = Retrying(world.fake, sleep=waits.append)
    world.fake.faults += [("insert_event", "before", ApiError(403, "rateLimitExceeded")),
                          ("insert_event", "before", ApiError(429, retry_after=50)),
                          ("insert_event", "after", ApiError(503))]      # it worked, but the answer was lost
    assert world.rec.apply(make("a", "b")).errors == []
    assert world.live() == ["A", "B"]
    assert 1 <= waits[0] < 2 and 50 <= waits[1] < 51 and 4 <= waits[2] < 5


def test_an_ongoing_outage_stops_the_run_and_the_next_one_finishes(world):
    world.rec.client = Retrying(world.fake, attempts=2, sleep=lambda s: None)
    world.fake.faults += [("insert_event", "before", ApiError(503))] * 2
    r = world.rec.apply(make("a", "b", "c"))
    assert r.created == 0 and "stopped early" in r.errors[-1] and world.fake.calls.count("insert_event") == 2
    assert world.rec.apply(make("a", "b", "c")).created == 3


def test_one_refused_event_does_not_block_the_rest(world):
    world.fake.faults.append(("insert_event", "before", ApiError(400, "invalid")))
    r = world.rec.apply(make("a", "b"))
    assert (r.created, len(r.errors), world.live()) == (1, 1, ["B"])


def test_a_failed_read_changes_nothing(world):
    world.rec.apply(make("a"))
    world.fake.calls.clear()
    world.fake.faults.append(("list_events", "before", ApiError(500)))
    with pytest.raises(ApiError):
        world.rec.apply(make("b"))
    assert world.writes() == []


def test_calendar_creation_is_not_blindly_repeated(world):
    client = Retrying(world.fake, sleep=lambda s: None)
    world.fake.faults.append(("create_calendar", "after", ApiError(0)))
    with pytest.raises(ApiError):
        client.create_calendar({})
    assert world.fake.calls.count("create_calendar") == 1


def test_only_one_run_at_a_time(world):
    from calendar_reconciler.state import State
    with State(world.state.folder) as other, other.lock():
        with pytest.raises(ReconcilerError, match="in progress"):
            world.rec.apply(make("a"))
    assert world.rec.apply(make("a")).created == 1
