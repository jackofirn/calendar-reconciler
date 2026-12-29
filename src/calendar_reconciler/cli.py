"""The command line. With no command it runs `plan`, which changes nothing."""
from __future__ import annotations

import argparse
import ipaddress
import json
import secrets
import sys
import tempfile
from pathlib import Path

from . import auth
from .client import Retrying
from .config import Config, load_config
from .errors import ConfigError, ReconcilerError, SafetyStop
from .fake import FakeCalendar
from .ics import render_ics
from .model import parse_items
from .reconcile import Plan, Reconciler, make_plan
from .server import feed_url, make_server
from .state import State, data_home

SAMPLE_CONFIG = '''\
# Names this list in the marker on every event. Don't change it once you have connected.
name = "{name}"
timezone = "America/New_York"
default_duration_minutes = 30

[source]
type = "json"                 # json, csv or sqlite
path = "items.json"           # relative to this file

[calendar]
title = "My items"            # the separate calendar that gets created

[safety]
max_delete_share = 0.25       # stop when a run would delete more than this share of the events

[feed]
title = "My items"
# public_url = "https://calendar.example.com"   # the https address in front of serve-ics, if any
'''

SAMPLE_ITEMS = [
    {"id": "essay-1", "title": "Essay draft due", "start": "2027-02-05T17:00", "reminders": [1440, 60]},
    {"id": "club", "title": "Robotics club", "start": "2027-01-19T18:30", "duration_minutes": 90,
     "location": "Room 101", "recurrence": "FREQ=WEEKLY;BYDAY=TU;UNTIL=20270427", "exdates": ["2027-03-16"]},
    {"id": "trip", "title": "Museum trip", "start": "2027-03-20", "end": "2027-03-21", "busy": False},
]


def show_plan(plan: Plan) -> None:
    signs = {"create": "+", "update": "~", "delete": "-"}
    for a in plan.actions:
        print(f"  {signs[a.kind]} {a.kind}  {a.title}  ({a.why})")
    for note in plan.notes:
        print(f"  note: {note}")
    print(f"Plan: {len(plan.of('create'))} to create, {len(plan.of('update'))} to update, "
          f"{len(plan.of('delete'))} to delete, {plan.unchanged} unchanged.")


def reconciler(cfg: Config, state: State) -> Reconciler:
    client = Retrying(auth.google_client(state, allow_primary=cfg.allow_primary))
    return Reconciler(client, state, cfg.name, allow_primary=cfg.allow_primary,
                      max_delete_share=cfg.max_delete_share)


def cmd_plan(args, cfg: Config, state: State) -> int:
    items = cfg.items()
    if not state.token_file.exists() or not state.get("calendar_id"):
        print("Not connected to Google yet, so this assumes an empty calendar.")
        show_plan(make_plan(items, [], cfg.name, {}))
        return 0
    rec = reconciler(cfg, state)
    plan = rec.plan(items)
    show_plan(plan)
    if warning := rec.delete_warning(plan):
        print(f"apply would refuse: {warning}.")
    print("Nothing was changed. To do it: calendar-reconciler apply" if plan.actions else "Nothing to do.")
    return 0


def cmd_apply(args, cfg: Config, state: State) -> int:
    result = reconciler(cfg, state).apply(cfg.items(), allow_deletes=args.allow_deletes,
                                          report=lambda line: print(f"  {line}", flush=True))
    print(f"Done: {result.created} created, {result.updated} updated, {result.deleted} deleted, "
          f"{result.unchanged} unchanged, {len(result.errors)} problem(s).")
    for error in result.errors:
        print(f"  {error}", file=sys.stderr)
    return 1 if result.errors else 0


def cmd_connect(args, cfg: Config, state: State) -> int:
    if args.sign_in or not state.token_file.exists():
        auth.sign_in(state, args.client_file, allow_primary=cfg.allow_primary, port=args.port,
                     browser=not args.no_browser)
        print(f"Signed in. The sign-in is kept in {state.token_file}")
    reconciler(cfg, state).connect(title=cfg.calendar_title, timezone=cfg.timezone,
                                   calendar_id=args.calendar_id, new=args.new_calendar)
    print("A calendar is linked. See what would change with: calendar-reconciler plan")
    return 0


def cmd_logout(args, cfg: Config, state: State) -> int:
    state.token_file.unlink(missing_ok=True)
    print("The saved Google sign-in is deleted from this computer; the calendar is untouched.\n"
          "To withdraw the permission too: https://myaccount.google.com/connections")
    return 0


def cmd_export(args, cfg: Config, state: State) -> int:
    data = render_ics(cfg.items(), name=cfg.name, title=cfg.feed_title)
    if str(args.output) == "-":
        sys.stdout.buffer.write(data)
    else:
        args.output.write_bytes(data)
        print(f"Wrote {args.output}")
    return 0


def loopback(host: str) -> bool:
    try:
        return host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def cmd_serve(args, cfg: Config, state: State) -> int:
    cfg.items()                               # fail now, not on the first request
    try:
        server = make_server(args.host, args.port, secret=state.feed_secret(), load=cfg.items, name=cfg.name,
                             title=cfg.feed_title)
    except OSError as e:
        raise ReconcilerError(f"can't listen on {args.host}:{args.port} ({e.strerror})") from None
    if not loopback(args.host):
        print("Warning: others on this network can reach the server, and plain http lets them read the secret "
              "address. Put https in front of it.", file=sys.stderr)
    print(f"Serving the feed on {args.host}:{args.port}. Its address holds a secret, so it isn't shown here: "
          "run calendar-reconciler feed-url. Stop with Ctrl+C.", flush=True)
    with server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


def cmd_feed_url(args, cfg: Config, state: State) -> int:
    secret = state.feed_secret(rotate=args.rotate)
    print(feed_url(cfg.public_url or f"http://127.0.0.1:{args.port}", secret))
    print("Anyone with this address can read the feed." + (
        " The old address stops working when serve-ics is restarted." if args.rotate else ""), file=sys.stderr)
    return 0


def cmd_init(args) -> int:
    config = args.config
    items = config.parent / "items.json"
    for path in (config, items):
        if path.exists():
            raise ConfigError(f"{path} already exists; nothing was written")
    config.parent.mkdir(parents=True, exist_ok=True)
    items.write_text(json.dumps(SAMPLE_ITEMS, indent=2) + "\n", encoding="utf-8")
    config.write_text(SAMPLE_CONFIG.format(name=f"list-{secrets.token_hex(4)}"), encoding="utf-8")
    print(f"Wrote {config} and {items}. Set your time zone, then run: calendar-reconciler plan")
    return 0


def cmd_demo(args) -> int:
    """A whole life cycle against the built-in fake calendar. No account, no network, no files kept."""
    def items(rows):
        return parse_items(rows, timezone="America/New_York")

    with tempfile.TemporaryDirectory() as folder, State(Path(folder) / "demo") as state:
        fake = FakeCalendar()
        rec = Reconciler(fake, state, "demo")
        calendar = rec.connect(title="Demo", timezone="America/New_York")

        def step(heading, rows, apply=True):
            print(f"\n{heading}")
            show_plan(rec.plan(items(rows)))
            if apply:
                rec.apply(items(rows))

        print("Demo with made-up items and a pretend calendar. Google is not contacted.")
        rows = [*SAMPLE_ITEMS, {"id": "dentist", "title": "Dentist", "start": "2027-02-11T09:00"},
                {"id": "gym", "title": "Gym", "start": "2027-02-12T07:00"}]
        step("1. Five items, empty calendar", rows)
        step("2. Run it again: nothing to do", rows)
        rows = [{**rows[0], "start": "2027-02-08T17:00"}, *rows[1:4]]
        step("3. The essay moved and the gym was removed from the list", rows)
        event = next(e for e in fake.live(calendar) if e["summary"] == "Dentist")
        fake.delete_event(calendar, event["id"], "")
        step("4. Someone deleted the dentist event in the calendar", rows)
        print("\n5. The list is suddenly empty (a broken export, say)")
        try:
            rec.apply([])
        except SafetyStop as e:
            print(f"  Stopped: {e}")
        print(f"\n{len(fake.live(calendar))} events are still on the calendar.")
    return 0


def cmd_web(args) -> int:
    from .web import create_app, demo_items
    if not args.demo:
        return create_app(args.config).serve(args.port)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        config = Path(folder) / "calendar-reconciler.toml"
        config.write_text(SAMPLE_CONFIG.format(name="demo"), encoding="utf-8")
        (Path(folder) / "items.json").write_text(json.dumps(demo_items(), indent=2), encoding="utf-8")
        return create_app(config, demo=True).serve(args.port)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="calendar-reconciler", description=(
        "Keep a Google Calendar matching a local list, and publish the list as an ICS feed. "
        "With no command: plan."))
    p.add_argument("-c", "--config", type=Path, default=Path("calendar-reconciler.toml"),
                   help="config file (default: %(default)s)")
    sub = p.add_subparsers(dest="command", metavar="command")

    def add(name, func, text):
        s = sub.add_parser(name, help=text, description=text)
        s.set_defaults(func=func)
        return s

    add("demo", cmd_demo, "show how it works on a pretend calendar; needs no account")
    s = add("web", cmd_web, "open the web page on this computer")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--demo", action="store_true", help="with made-up items and a pretend calendar")
    add("init", cmd_init, "write a sample config and item list")
    add("plan", cmd_plan, "show what apply would do; changes nothing (the default)")
    s = add("apply", cmd_apply, "change the calendar to match the list")
    s.add_argument("--allow-deletes", type=int, default=0, metavar="N",
                   help="let this run delete up to N events even if that is over the safety limit")
    s = add("connect", cmd_connect, "sign in to Google and create or link the calendar")
    s.add_argument("--client-file", type=Path, default=Path("client_secret.json"),
                   help="the OAuth client downloaded from Google (default: %(default)s)")
    s.add_argument("--sign-in", action="store_true", help="sign in again even if a sign-in is saved")
    s.add_argument("--no-browser", action="store_true", help="print the sign-in address, don't open a browser")
    s.add_argument("--port", type=int, default=0, help="local port for Google's answer (default: any free one)")
    which = s.add_mutually_exclusive_group()
    which.add_argument("--calendar-id", help="link a calendar this tool made for this list earlier")
    which.add_argument("--new-calendar", action="store_true", help="create another calendar and use that")
    add("logout", cmd_logout, "delete the saved Google sign-in")
    s = add("export-ics", cmd_export, "write the list to an .ics file")
    s.add_argument("output", type=Path, nargs="?", default=Path("calendar.ics"),
                   help="file to write, or - for standard output (default: %(default)s)")
    s = add("serve-ics", cmd_serve, "serve the list as a feed that calendar apps can subscribe to")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8765)
    s = add("feed-url", cmd_feed_url, "show the feed's secret address")
    s.add_argument("--port", type=int, default=8765, help="the port serve-ics uses")
    s.add_argument("--rotate", action="store_true", help="make a new secret; the old address stops working")
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")          # old Windows consoles can't print every letter
    args = parser().parse_args(argv)
    func = getattr(args, "func", cmd_plan)
    try:
        if func in (cmd_demo, cmd_init, cmd_web):
            return func(args)
        cfg = load_config(args.config)
        with State(data_home() / cfg.name) as state:
            return func(args, cfg, state)
    except ReconcilerError as e:
        print(f"{'Stopped' if isinstance(e, SafetyStop) else 'Error'}: {e}", file=sys.stderr)
        return 3 if isinstance(e, SafetyStop) else 2
    except OSError as e:
        print(f"Error: {e.strerror or type(e).__name__}: {e.filename or ''}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
