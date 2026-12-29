"""The web page: edit the list, see what would change in the calendar, then make it so."""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import quote
from zoneinfo import available_timezones

from . import auth
from .client import Retrying
from .config import load_config
from .errors import ConfigError, ReconcilerError
from .fake import FakeCalendar
from .ics import render_ics
from .reconcile import Reconciler, make_plan
from .state import State, data_home, write_private
from .webui import App, Download, Go, Refused, options, text_input

REPEATS = [("", "Once"), ("FREQ=DAILY", "Every day"), ("FREQ=WEEKLY", "Every week"), ("FREQ=WEEKLY;INTERVAL=2", "Every 2 weeks"),
           ("FREQ=MONTHLY", "Every month"), ("FREQ=YEARLY", "Every year")]
REMIND = [("", "No reminder"), ("0", "At the start"), ("10", "10 minutes before"), ("60", "1 hour before"), ("1440", "1 day before"), ("1440;60", "1 day and 1 hour before")]
FILL_ZONE = "const z=document.querySelector('[name=timezone]');if(z&&!z.value)z.value=Intl.DateTimeFormat().resolvedOptions().timeZone||''"


def _save(path: Path, text: str) -> None:
    fresh = path.with_name(path.name + ".new")
    fresh.write_text(text, encoding="utf-8")
    os.replace(fresh, path)


def create_app(file: Path, *, demo: bool = False) -> App:
    file = Path(file)
    fake = FakeCalendar() if demo else None
    ui = App("Calendar reconciler", nav=[("/", "My list"), ("/calendar", "Calendar"), *([] if demo else [("/settings", "Settings")])],
             footer="It only ever changes events it made itself.",
             banner="Demo: made-up items and a pretend calendar. Google is not contacted." if demo else "")
    signing: dict = {"on": False, "error": ""}

    def config():
        try:
            return load_config(file)
        except ReconcilerError as e:
            raise Refused(str(e)) from None

    def editable(cfg) -> Path:
        if cfg.source_type != "json":
            raise Refused(f"Your list is read from {cfg.source_path.name}. Change it there; this page only edits JSON lists.")
        return cfg.source_path

    def rows(cfg) -> list[dict]:
        try:
            found = json.loads(editable(cfg).read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError) as e:
            raise Refused(f"{cfg.source_path} can't be read: {e}") from None
        found = found.get("items") if isinstance(found, dict) else found
        if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
            raise Refused(f"{cfg.source_path} doesn't hold a list of items.")
        return found

    def write(cfg, changed: list[dict]) -> None:
        """Save, but only a list the rest of the program accepts."""
        from .model import parse_items
        try:
            parse_items(changed, timezone=cfg.timezone, duration_minutes=cfg.duration_minutes)
        except ConfigError as e:
            raise Refused(str(e)) from None
        _save(editable(cfg), json.dumps(changed, indent=2, ensure_ascii=False) + "\n")

    def linked(cfg, work):
        """work(reconciler) when a calendar is connected, else None."""
        with State(data_home() / cfg.name if not demo else file.parent / "state") as state:
            if not state.get("calendar_id") or not demo and not state.token_file.exists():
                if not demo:
                    return None
                Reconciler(fake, state, cfg.name).connect(title="Demo", timezone=cfg.timezone)
            client = fake if demo else Retrying(auth.google_client(state, allow_primary=cfg.allow_primary))
            return work(Reconciler(client, state, cfg.name, allow_primary=cfg.allow_primary, max_delete_share=cfg.max_delete_share))

    def guarded(work):
        try:
            return work()
        except ReconcilerError as e:
            raise Refused(str(e)) from None

    def item_form(raw: dict, old: str = "") -> str:
        start, end = str(raw.get("start", "")), str(raw.get("end", ""))
        minutes, whole = str(raw.get("duration_minutes", "")), len(start) == 10
        remind = raw.get("reminders") or ""
        remind = ";".join(map(str, remind)) if isinstance(remind, list) else str(remind)
        rule, until = str(raw.get("recurrence", "")), ""
        if m := re.fullmatch(r"(.*?);UNTIL=(\d{4})(\d\d)(\d\d)", rule):
            rule, until = m[1], f"{m[2]}-{m[3]}-{m[4]}"
        repeats = REPEATS if rule in dict(REPEATS) else [*REPEATS, (rule, f"Keep the rule {rule}")]
        reminders = REMIND if remind in dict(REMIND) else [*REMIND, (remind, f"Keep {remind} minutes")]
        clock = start[11:16] if len(start) > 10 else ""
        return f"""<form class="card" method="post" action="/save"><input type="hidden" name="old" value="{escape(old)}"><h2>{"Change it" if old else "Add something"}</h2>
{text_input("title", "What", str(raw.get("title", "")), required=True)}<div class="row">
{text_input("day", "Day", start[:10], type="date", required=True)}
{text_input("time", "Time", clock, "leave empty for the whole day", type="time")}
{text_input("minutes", "Minutes", minutes, "for something with a time", type="number", min=1) if not end or whole else text_input("end", "Ends", end[:16], type="datetime-local")}
{text_input("last", "Last day", end[:10] if whole else "", "for something that lasts days", type="date")}</div>
<div class="row"><label>Repeats<select name="repeat">{options(repeats, rule)}</select></label>{text_input("until", "Repeats until", until, type="date")}
<label>Reminder<select name="remind">{options(reminders, remind)}</select></label></div>
{text_input("location", "Place (optional)", str(raw.get("location", "")))}
<label class="check"><input type="checkbox" name="free" value="1"{" checked" if raw.get("busy", True) in (False, "no") else ""}> Show me as free during it</label>
<button>{"Save" if old else "Add"}</button></form>"""

    @ui.page("/")
    def home(req):
        if not file.exists():
            return start_page(req)
        cfg = config()
        if cfg.source_type != "json":
            items = guarded(cfg.items)
            listed = "".join(f"<li>{escape(i.title)}: {escape(str(i.start))}</li>" for i in items)
            return f'<h1>My list</h1><div class="card"><p>Read from {escape(str(cfg.source_path))}. Change it there.</p><ul>{listed}</ul></div>'
        all_rows, body = rows(cfg), ""
        for r in sorted(all_rows, key=lambda r: str(r.get("start"))):
            start = str(r.get("start", ""))
            try:
                moment = datetime.fromisoformat(start) if len(start) > 10 else date.fromisoformat(start)
                shown = f"{moment:%a %b} {moment.day}, {moment.year}" + (f", {moment:%H:%M}" if len(start) > 10 else "")
            except ValueError:
                shown = start
            again = " <span class='tag'>repeats</span>" if r.get("recurrence") else ""
            place = f"<br><small>{escape(str(r['location']))}</small>" if r.get("location") else ""
            body += (f'<tr><td>{escape(shown)}<td>{escape(str(r.get("title")))}{again}{place}<td><div class="bar"><a href="/item?id={quote(str(r.get("id")))}">Change</a>'
                     f'<form method="post" action="/remove"><input type="hidden" name="id" value="{escape(str(r.get("id")))}"><button class="quiet small">Remove</button></form></div></tr>')
        table = f'<div class="scroll"><table><thead><tr><th>When<th>What<th></tr></thead><tbody>{body}</tbody></table></div>' if body else "<p>Your list is empty.</p>"
        return f"""<h1>My list</h1><p class="lead">This list is in charge. The calendar is changed to match it.</p><div class="card">{table}
<div class="bar"><a class="button" href="/calendar">Compare with the calendar</a><a class="button quiet" href="/calendar.ics">Download for any calendar app</a></div></div>
{item_form({"duration_minutes": cfg.duration_minutes})}"""

    def start_page(req):
        zones = "".join(f"<option>{z}</option>" for z in sorted(available_timezones()))
        return f"""<h1>Keep a calendar in step with a list</h1><p class="lead">You keep the list. This makes a separate Google calendar match it, and
shows every change before it is made.</p><form class="card" method="post" action="/start"><h2>Start a list</h2>
{text_input("title", "Name of the calendar", "My items", required=True)}{text_input("timezone", "Your time zone", "", list="zones", required=True)}
<datalist id="zones">{zones}</datalist><button>Start</button></form>""", FILL_ZONE

    @ui.action("/start")
    def start(req):
        if file.exists():
            return Go("/")
        file.parent.mkdir(parents=True, exist_ok=True)
        title, tz = json.dumps(req.get("title").strip() or "My items", ensure_ascii=False), json.dumps(req.get("timezone").strip())
        text = (f'name = "list-{secrets.token_hex(4)}"   # marks this list\'s events; never change it\ntimezone = {tz}\n\n[source]\ntype = "json"\npath = "items.json"\n\n'
                f"[calendar]\ntitle = {title}\n\n[safety]\nmax_delete_share = 0.25\n\n[feed]\ntitle = {title}\n")
        _save(file, text)
        try:
            load_config(file)
        except ReconcilerError as e:
            file.unlink()
            raise Refused(str(e)) from None
        if not (file.parent / "items.json").exists():
            _save(file.parent / "items.json", "[]\n")
        return Go("/", "Ready. Add your first item below.")

    @ui.page("/item")
    def item(req):
        found = next((r for r in rows(config()) if str(r.get("id")) == req.get("id")), None)
        if found is None:
            raise Refused("That item is no longer on the list.")
        return f"<h1>{escape(str(found.get('title')))}</h1>{item_form(found, str(found['id']))}"

    @ui.action("/save")
    def save(req):
        cfg = config()
        all_rows, old = rows(cfg), req.get("old")
        before = next((r for r in all_rows if str(r.get("id")) == old), None)
        if old and before is None:
            raise Refused("That item is no longer on the list.")
        new = {k: v for k, v in (before or {"id": f"item-{secrets.token_hex(4)}"}).items()
               if k not in ("title", "start", "end", "duration_minutes", "location", "recurrence", "reminders", "busy")}
        day, clock = req.get("day"), req.get("time")
        new["title"], new["start"] = req.get("title").strip(), f"{day}T{clock}" if clock else day
        if before and len(str(before.get("start", ""))) > 16 and str(before["start"])[:16] == new["start"]:
            new["start"] = before["start"]                        # keep an offset or seconds the form doesn't show
        if clock:
            if req.get("end"):
                new["end"] = req.get("end")
            else:
                new["duration_minutes"] = int(req.get("minutes") or cfg.duration_minutes)
        elif req.get("last"):
            new["end"] = req.get("last")
        if rule := req.get("repeat"):
            until = req.get("until").replace("-", "")
            new["recurrence"] = rule + (f";UNTIL={until}" if until else "")
        else:
            new.pop("exdates", None)
        if remind := req.get("remind"):
            new["reminders"] = [int(x) for x in remind.split(";")]
        if req.get("location").strip():
            new["location"] = req.get("location").strip()
        if req.get("free"):
            new["busy"] = False
        write(cfg, [new if r is before else r for r in all_rows] if before else [*all_rows, new])
        return Go("/", f"Saved {new['title']}. The calendar changes when you say so, on the Calendar page.")

    @ui.action("/remove")
    def remove(req):
        cfg = config()
        all_rows = rows(cfg)
        write(cfg, [r for r in all_rows if str(r.get("id")) != req.get("id")])
        return Go("/", "Removed from the list.")

    @ui.page("/calendar.ics")
    def ics(req):
        cfg = config()
        return Download("calendar.ics", guarded(lambda: render_ics(cfg.items(), name=cfg.name, title=cfg.feed_title)), "text/calendar")

    @ui.page("/calendar")
    def calendar(req):
        if not file.exists():
            return '<h1>Calendar</h1><p class="card">Start a list first, on the My list page.</p>'
        cfg = config()
        items = guarded(cfg.items)
        found = guarded(lambda: linked(cfg, lambda rec: (rec.plan(items), rec.delete_warning(rec.plan(items)))))
        connected = found is not None
        plan, warning = found or (make_plan(items, [], cfg.name, {}), None)
        words = {"create": ("ok", "Add"), "update": ("warn", "Change"), "delete": ("bad", "Remove")}
        body = "".join(f'<tr><td><span class="tag {words[a.kind][0]}">{words[a.kind][1]}</span><td>{escape(a.title)}<td><small>{escape(a.why)}</small></tr>' for a in plan.actions)
        table = f'<div class="scroll"><table><tbody>{body}</tbody></table></div>' if body else "<p>The calendar already matches your list.</p>"
        notes = "".join(f'<p class="dim">{escape(n)}</p>' for n in plan.notes)
        if not connected:
            return f"""<h1>Calendar</h1>{sign_in_card()}<div class="card"><h2>What would be added</h2>{table}</div>
<div class="card"><h2>Don't want to connect Google?</h2><p>Download the list and import it in any calendar app. You repeat that when the list changes.</p><a class="button quiet" href="/calendar.ics">Download</a></div>"""
        deletes = len(plan.of("delete"))
        sure = (f'<div class="msg warn">Careful: {escape(warning)}.</div><label class="check"><input type="checkbox" name="deletes" value="{deletes}" required> Yes, really remove {deletes}</label>' if warning else "")
        button = f'<form method="post" action="/apply"><input type="hidden" name="back" value="/calendar">{sure}<button>Make the calendar match</button></form>' if body else ""
        pretend = ""
        if demo:
            with State(file.parent / "state") as state:
                events = sorted(fake.live(state.get("calendar_id")), key=lambda e: str(e["start"]))
            listed = "".join(f"<li>{escape(e['summary'])} <small>{escape(str(next(iter(e['start'].values()))))[:16].replace('T', ' ')}</small></li>" for e in events)
            pretend = f"""<div class="card"><h2>The pretend calendar</h2><ul>{listed or "<li>Empty</li>"}</ul><form method="post" action="/tamper"><button class="quiet"{"" if events else " disabled"}>Delete one by hand, as if in Google Calendar</button></form></div>"""
        return f'<h1>Calendar</h1><div class="card"><h2>What would change</h2>{table}{notes}<p class="dim">{plan.unchanged} already right.</p>{button}</div>{pretend}'

    @ui.action("/apply")
    def apply(req):
        cfg = config()
        items, allowed = guarded(cfg.items), int(req.get("deletes") or 0)
        result = guarded(lambda: linked(cfg, lambda rec: rec.apply(items, allow_deletes=allowed)))
        if result is None:
            raise Refused("Connect Google first.")
        text = f"{result.created} added, {result.updated} changed, {result.deleted} removed."
        return Go("/calendar", "\n".join([text, *result.errors]), not result.errors)

    @ui.action("/tamper")
    def tamper(req):
        if not demo:
            raise Refused("Only in the demo.")
        with State(file.parent / "state") as state:
            calendar_id = state.get("calendar_id")
        event = fake.live(calendar_id)[0]
        fake.delete_event(calendar_id, event["id"], "")
        return Go("/calendar", f"{event['summary']} is gone from the calendar, but it is still on your list.")

    if demo:
        return ui

    def sign_in_card() -> str:
        problem = f'<div class="msg bad">{escape(signing["error"])}</div>' if signing["error"] else ""
        if signing["on"]:
            return '<div class="msg warn">A Google page opened in your browser. Finish there, then <a href="/calendar">look again</a>.</div>'
        return f"""{problem}<form class="card" method="post" action="/connect" enctype="multipart/form-data"><input type="hidden" name="back" value="/calendar">
<h2>Connect Google Calendar</h2><p>Google wants every program to have its own key. Yours is free and takes about 5 minutes, once:</p><ol class="steps">
<li>Open <a href="https://console.cloud.google.com/auth/overview/personal" target="_blank" rel="noreferrer">Google's page for personal apps</a> with the account whose calendar you want, and let it make a project.</li>
<li>Choose <b>Desktop app</b>, accept the terms and press <b>Continue</b>.</li><li>Press <b>Download JSON</b>. Google shows it only once.</li>
<li><a href="https://console.cloud.google.com/flows/enableapi?apiid=calendar-json.googleapis.com" target="_blank" rel="noreferrer">Turn on the Calendar API</a> for that project.</li>
<li>Choose the downloaded file here and press Connect. Then allow the access on the page that opens.</li></ol>
<label>The file from Google<input type="file" name="client" accept=".json" required></label><button>Connect</button>
<p class="dim">It can only see calendars it makes itself, never your other ones. If Google doesn't offer you this page, docs/SETUP.md has another way.</p></form>"""

    @ui.action("/connect")
    def connect(req):
        cfg = config()
        content = req.files.get("client", ("", b""))[1]
        if not content:
            raise Refused("Choose the file you downloaded from Google.")
        if signing["on"]:
            raise Refused("A sign-in is already open in your browser.")
        client_file = data_home() / cfg.name / "client_secret.json"
        write_private(client_file, content.decode("utf-8", "replace"))
        signing.update(on=True, error="")

        def work():
            try:
                with State(data_home() / cfg.name) as state:
                    auth.sign_in(state, client_file, allow_primary=cfg.allow_primary)
                    client = Retrying(auth.google_client(state, allow_primary=cfg.allow_primary))
                    Reconciler(client, state, cfg.name, allow_primary=cfg.allow_primary).connect(title=cfg.calendar_title, timezone=cfg.timezone)
            except Exception as e:  # noqa: BLE001 - told on the page
                signing["error"] = str(e) if isinstance(e, ReconcilerError) else f"The sign-in stopped ({type(e).__name__})."
            finally:
                signing["on"] = False
        threading.Thread(target=work, daemon=True).start()
        return Go("/calendar")

    @ui.page("/settings")
    def settings(req):
        if not file.exists():
            return '<h1>Settings</h1><p class="card">Start a list first, on the My list page.</p>'
        cfg = config()
        with State(data_home() / cfg.name) as state:
            signed = state.token_file.exists()
        out = ('<form method="post" action="/logout"><button class="quiet">Sign out of Google</button></form>' if signed else "<p>Not connected to Google.</p>")
        return f"""<h1>Settings</h1><div class="card"><p>Calendar: <b>{escape(cfg.calendar_title)}</b><br>Time zone: {escape(cfg.timezone)}</p>
<p class="dim">Everything else is in {escape(str(file))}. docs in the project folder explain each line.</p>{out}</div>"""

    @ui.action("/logout")
    def logout(req):
        cfg = config()
        with State(data_home() / cfg.name) as state:
            state.token_file.unlink(missing_ok=True)
        (data_home() / cfg.name / "client_secret.json").unlink(missing_ok=True)
        return Go("/settings", "Signed out here; the calendar is untouched. To withdraw the permission too, open myaccount.google.com/connections.")

    return ui


def demo_items(today: date | None = None) -> list[dict]:
    """A few made-up items in the coming weeks."""
    today = today or date.today()

    def day(n: int) -> str:
        return (today + timedelta(days=n)).isoformat()
    return [{"id": "essay-1", "title": "Essay draft due", "start": f"{day(5)}T17:00", "reminders": [1440, 60]},
            {"id": "club", "title": "Robotics club", "start": f"{day(2)}T18:30", "duration_minutes": 90, "location": "Room 101",
             "recurrence": f"FREQ=WEEKLY;UNTIL={day(90).replace('-', '')}"},
            {"id": "trip", "title": "Museum trip", "start": day(12), "end": day(13), "busy": False},
            {"id": "dentist", "title": "Dentist", "start": f"{day(8)}T09:00"}]
