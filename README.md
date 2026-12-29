# calendar-reconciler

Keep a Google Calendar matching a list on your computer. You keep the list (a JSON or CSV file, or a SQLite
table); this tool creates, changes and deletes events until the calendar says the same. The list is always
right: edits made in Google Calendar are put back.

It can also publish the same list as an `.ics` feed, which needs no Google account.

It is built to be safe to run unattended. It shows its plan first, touches only events it made itself, and
stops if a run would delete too much. It is unofficial and not connected with Google; you use the Calendar API
with your own Google project, under Google's terms.

![The demo: an event deleted from the calendar is about to be put back](docs/demo.png)

## Install

No programming needed. Works on Windows, Mac and Linux.

1. **Install Python** 3.11 or newer from [python.org/downloads](https://www.python.org/downloads/). On Windows, tick
   **Add python.exe to PATH** on the installer's first screen. On Ubuntu or Debian, run
   `sudo apt install python3 python3-venv` instead.
2. **Download this project:** [get the ZIP](https://github.com/jackofirn/calendar-reconciler/archive/refs/heads/main.zip), or press the green **Code** button at the top of this page, then **Download ZIP**.
3. **Extract the ZIP.** On Windows, right-click it and choose **Extract All**; starting it from inside the ZIP doesn't work.
4. **Start it** from the extracted folder:

   | | |
   |---|---|
   | Windows | double-click `start.bat` |
   | Mac | double-click `start.command` |
   | Linux | open a terminal in the folder and run `./start.command` |

The first start sets everything up inside the project folder, which can take a minute and needs the internet. Then it asks what you want:

```text
  1. Try it with a pretend calendar
  2. Keep my own list and calendar
```

Type a number and press Enter. Your browser opens by itself. Keep the black window open while you use the page.

<details>
<summary><b>It doesn't start?</b></summary>

- **Windows shows a security warning.** Check where the download came from and review the startup scripts before running them. If you are unsure, cancel.
- **"Python is not installed yet"** on Windows, though it is: run Python's installer again, choose **Modify**, and turn on
  **Add Python to environment variables**.
- **macOS blocks the launcher.** Check the source of the download and review the scripts. If you trust the code, open Terminal in the extracted folder and run `python3 start.py`.
- **"Permission denied"** on Mac or Linux: run `python3 start.py` in the folder instead.
- **No page opens:** the black window shows the address, like `http://127.0.0.1:8000/`. Type it into your browser.
- **The setup stopped halfway:** check your internet connection and start it again. For a fresh install, rename the project’s hidden `.venv` folder to `.venv-backup` and restart.

</details>

### First steps

1. Choose **1** first: make the pretend calendar match the list, delete an event "by hand", and see it come back.
2. For your own list, choose **2**, give the calendar a name and add what you have.
3. The easy way: press **Download for any calendar app** and import the file. You repeat that when the list changes.
4. To let it update a Google calendar by itself, open **Calendar** and follow the steps there. Google makes you create a free
   "project" first, which takes about 10 minutes.

### Stop, update, remove

- **Stop:** close the black window. **Start again:** the same way as the first time.
- **Your data:** in the folder `.calendar-reconciler` in your home folder, so replacing the project folder doesn't touch it.
- **Update:** download the ZIP again and use the new folder instead of the old one.
- **Remove:** delete the project folder and `.calendar-reconciler` in your home folder.

## With a terminal

The same without the start file, for people who are used to it. Open a terminal in the project folder.

You need Python 3.11 or newer.

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install .
calendar-reconciler demo
```

On macOS and Linux, type `python3` if `python` is not found. The demo uses a pretend calendar in memory. Part of
what it prints:

```text
3. The essay moved and the gym was removed from the list
  ~ update  Essay draft due  (changed in the list)
  - delete  Gym  (not in the list)
Plan: 0 to create, 1 to update, 1 to delete, 3 unchanged.

5. The list is suddenly empty (a broken export, say)
  Stopped: this would delete 4 of 4 events, more than the 25% limit (max_delete_share). ...
```

`calendar-reconciler web` opens the page, and `calendar-reconciler web --demo` opens it with a pretend calendar.

## Use it

```bash
calendar-reconciler init           # writes calendar-reconciler.toml and items.json; edit both
calendar-reconciler plan           # shows what would change (also what runs with no command)
calendar-reconciler connect --client-file client_secret.json     # once: sign in, make the calendar
calendar-reconciler apply          # makes the changes
```

`connect` needs an OAuth client file from Google. [docs/SETUP.md](docs/SETUP.md) walks you through making one.

For the feed, with or without Google:

```bash
calendar-reconciler export-ics calendar.ics    # a file to import
calendar-reconciler serve-ics                  # a feed on this computer, port 8765
calendar-reconciler feed-url                   # its secret address, to paste into a calendar app
```

## The list

| Field | Meaning |
|---|---|
| `id` | Required. Never reuse or change it: it ties the item to its event |
| `title` | Required |
| `start` | Required. `2027-01-31T14:00`, or `2027-01-31` for all day. An offset (`-05:00`, `Z`) is allowed |
| `end` | Same form as `start`. For all-day items it is the last day, included |
| `duration_minutes` | Instead of `end`, for items with a time |
| `timezone` | Such as `Europe/Paris`; otherwise the config's |
| `description`, `location`, `url` | Text; `url` must be http(s) |
| `color` | 1 to 11, Google's event colors (not in the feed) |
| `busy` | `false` shows the time as free. Default `true` |
| `reminders` | Minutes before the start, at most 5: `[1440, 60]` |
| `recurrence` | A rule such as `FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20270501`. `start` must be the first occurrence |
| `exdates` | Dates to skip in a series: `["2027-03-15"]` |

In CSV and SQLite, separate several reminders or dates with `;`. If one item is invalid, the whole run stops,
because a list with a hole in it would delete an event. See [examples/](examples).

## Configuration

`calendar-reconciler.toml`, or another file with `-c FILE`:

| Setting | Default | Meaning |
|---|---|---|
| `name` | random, from `init` | Marks this list's events. Use one per list; don't change it later |
| `timezone` | required | For items without their own |
| `default_duration_minutes` | `30` | For items with a time but no end |
| `[source] type`, `path` | required | `json`, `csv` or `sqlite`; the path is relative to the config file |
| `[source] query` | `SELECT * FROM items` | SQLite only. The database is opened read-only |
| `[source.columns]` | none | `title = "task_name"` when your columns have other names |
| `[calendar] title` | `My items` | Name of the calendar `connect` creates |
| `[calendar] allow_primary` | `false` | Write into your main calendar; needs a wider Google permission |
| `[safety] max_delete_share` | `0.25` | Stop when a run would delete more than this share of its events |
| `[feed] title` | calendar title | Name of the feed |
| `[feed] public_url` | none | The https address in front of `serve-ics`, used by `feed-url` |

The sign-in and state live in a folder of your user account (`~/.local/share/calendar-reconciler`,
`~/Library/Application Support/calendar-reconciler` or `%APPDATA%\calendar-reconciler`). Set
`CALENDAR_RECONCILER_HOME` to move it.

Exit codes: 0 fine, 1 some events failed, 2 error, 3 stopped by a safety rule.

## How it stays safe

- **Only its own events.** It changes or deletes an event only if the event carries its private marker, has an id
  that this tool computes for that item, and is on the calendar it made for this list. A copy you make in Google fails
  the id check and is left alone. The primary calendar is refused unless `allow_primary` is set.
- **Narrow permission.** It asks for `calendar.app.created`, which covers only calendars the app made itself.
- **Mass deletes stop the run** before any change. `apply --allow-deletes N` lets one run through. A list that
  is missing or unreadable is an error, not an empty list.
- **Crashes don't duplicate.** Event ids are computed from the item, so creating one twice is refused by Google and
  the tool picks up the existing event. If it dies while creating the calendar itself, it asks before making another.
- **No blind overwrites.** Each write says which version it read; if the event changed since, it is checked again.
- **Google's limits.** Rate limits and outages are retried with growing pauses. A long outage ends the run, and the
  next one finishes it.
- **Secrets.** The Google token is in a file only you can read, and is never printed. The feed's address holds a random
  secret that the server log leaves out.

Times skipped by the spring clock change move forward an hour; times that happen twice in autumn mean the first,
unless you give an offset. A weekly 18:30 stays at 18:30 all year.

## From Python

```python
from calendar_reconciler import parse_items, render_ics

items = parse_items([{"id": "1", "title": "Exam", "start": "2027-02-01T09:00"}], timezone="America/Chicago")
open("calendar.ics", "wb").write(render_ics(items, name="my-list", title="My list"))
```

`Reconciler` in [reconcile.py](src/calendar_reconciler/reconcile.py) takes any object with the methods of
`CalendarClient`, such as the in-memory `FakeCalendar`.

## Limits

- It has been tested against a fake calendar and made-up HTTP answers, not against a live Google account. Look
  at `plan` before your first `apply`.
- One direction only. Nothing is read back into your list.
- If you edit a single occurrence of a series in Google, that one edit stays.
- No guests or invitations, no attachments.
- `serve-ics` speaks plain http on this computer. For Google Calendar to subscribe, it must be reachable from the
  internet over https; see [docs/SETUP.md](docs/SETUP.md#part-4-the-feed). Subscribers refresh when they like.
- In the feed, clock changes are written out for 29 years from the start of a series.

## Tests

```bash
pip install ".[test]"
python -m pytest
```

They never contact Google: any attempt to reach another computer fails the test.

## License

MIT, see [LICENSE](LICENSE).
