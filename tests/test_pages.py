"""The web page as a person uses it: fill in a form, press the button, read what comes back."""
import http.client
import threading
from urllib.parse import urlencode

import pytest

import json
from datetime import date

from calendar_reconciler.cli import SAMPLE_CONFIG
from calendar_reconciler.web import create_app, demo_items


class Site:
    def __init__(self, ui):
        self.server = ui.server(0)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def ask(self, method, path, body=None, headers=None):
        con = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        con.request(method, path, body, {"Origin": f"http://127.0.0.1:{self.port}", **(headers or {})})
        r = con.getresponse()
        text = r.read().decode("utf-8", "replace")
        return self.ask("GET", r.headers["Location"]) if r.status == 303 else (r.status, text)

    def get(self, path="/"):
        status, text = self.ask("GET", path)
        assert status == 200, text
        return text

    def post(self, where, /, **fields):
        """Press a form's button. The answer is the page that follows; `refused` is true if it shows an error."""
        status, text = self.ask("POST", where, urlencode(fields, doseq=True), {"Content-Type": "application/x-www-form-urlencoded"})
        self.refused = 'class="msg bad"' in text
        assert status == (400 if self.refused and status == 400 else 200), text
        return text

    def upload(self, path, field, name, data):
        body = (f'--x\r\nContent-Disposition: form-data; name="{field}"; filename="{name}"\r\n\r\n').encode() + data + b"\r\n--x--\r\n"
        status, text = self.ask("POST", path, body, {"Content-Type": "multipart/form-data; boundary=x"})
        self.refused = 'class="msg bad"' in text
        assert status == (400 if self.refused and status == 400 else 200), text
        return text


@pytest.fixture
def site():
    """site(app) -> that app, running."""
    started = []

    def start(ui):
        started.append(Site(ui))
        return started[-1]
    yield start
    for s in started:
        s.server.shutdown()
        s.server.server_close()


def test_demo_makes_the_calendar_match_and_puts_a_change_back(site, tmp_path):
    (tmp_path / "demo.toml").write_text(SAMPLE_CONFIG.format(name="demo"), encoding="utf-8")
    (tmp_path / "items.json").write_text(json.dumps(demo_items()), encoding="utf-8")
    s = site(create_app(tmp_path / "demo.toml", demo=True))
    before = s.get("/calendar")
    assert "Make the calendar match" in before
    after = s.post("/apply")
    assert "Make the calendar match" not in s.get("/calendar"), after
    s.post("/tamper")
    assert "Make the calendar match" in s.get("/calendar")


def test_your_own_list(site, tmp_path):
    s = site(create_app(tmp_path / "c.toml"))
    s.post("/start", title="Lab \"A\"", timezone="America/Chicago")
    text = s.post("/save", title="Tea <club>", day="2027-02-01", time="18:30", minutes="45", repeat="", remind="")
    assert "Tea &lt;club&gt;" in text
    ident = text.split('name="id" value="')[1].split('"')[0]
    assert 'value="18:30"' in s.get(f"/item?id={ident}")
    s.post("/save", old=ident, title="Tea party", day="2027-02-02", time="", last="2027-02-03")
    text = s.get()
    assert "Tea party" in text and "Tea &lt;club" not in text
    assert "SUMMARY:Tea party" in s.get("/calendar.ics")
    assert "Tea party" not in s.post("/remove", id=ident).split("<table")[-1].split("</table")[0].split("Add something")[0]


def test_mistakes_are_explained(site, tmp_path):
    s = site(create_app(tmp_path / "c.toml"))
    s.post("/start", title="x", timezone="Mars/Base")
    assert s.refused
    s.post("/start", title="x", timezone="America/Chicago")
    s.post("/save", title="No day", day="", time="")
    assert s.refused


def test_demo_items_are_in_the_future():
    assert all(str(i["start"])[:10] >= "2027-01-05" for i in demo_items(date(2027, 1, 5)))
