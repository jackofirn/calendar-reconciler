import socket

import pytest

from calendar_reconciler.fake import FakeCalendar
from calendar_reconciler.model import parse_items
from calendar_reconciler.reconcile import Reconciler
from calendar_reconciler.state import State

TZ = "America/New_York"


def make(*rows):
    """make("a", {"id": "b", ...}): a bare id becomes a simple item."""
    return parse_items([{"id": r, "title": r.upper(), "start": "2027-01-10T10:00"} if isinstance(r, str) else r
                        for r in rows], timezone=TZ)


@pytest.fixture(autouse=True)
def no_internet(monkeypatch):
    """No test may reach a real service, even through a library: only this computer's own address answers."""
    real = socket.getaddrinfo

    def only_local(host, *args, **kw):
        if host not in ("127.0.0.1", "localhost", None):
            raise AssertionError(f"a test tried to reach {host}")
        return real(host, *args, **kw)
    monkeypatch.setattr(socket, "getaddrinfo", only_local)


class World:
    def __init__(self, folder):
        self.fake = FakeCalendar()
        self.state = State(folder)
        self.rec = Reconciler(self.fake, self.state, "test")
        self.cal = self.rec.connect(title="Test", timezone=TZ)

    def live(self):
        return sorted(e["summary"] for e in self.fake.live(self.cal))

    def writes(self):
        return [c for c in self.fake.calls if c.split("_")[0] in ("insert", "update", "delete", "create")]


@pytest.fixture
def world(tmp_path):
    w = World(tmp_path / "state")
    w.fake.calls.clear()
    yield w
    w.state.close()
