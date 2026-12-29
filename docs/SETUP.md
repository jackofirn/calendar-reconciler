# Setup

> **The easy way is the start file:** see [Install](../README.md#install) in the README. This page covers
> manual installation in a terminal and troubleshooting. If you used the start file, skip the parts that install it.

Parts 1 to 3 connect a Google Calendar. If you only want the `.ics` feed, do part 1 and go to part 4.

Google moves its console pages around now and then. These steps follow Google's help pages as of December 2026
([Get started](https://support.google.com/cloud/answer/15544987),
[Manage App Audience](https://support.google.com/cloud/answer/15549945)).

## Part 1: your list

1. Install the tool as shown in the [README](../README.md) and make a folder for your files.
2. In that folder run `calendar-reconciler init`.
3. Open `calendar-reconciler.toml` and set `timezone` (for example `America/Chicago`).
4. Replace the sample items in `items.json` with yours, or point `[source]` at a CSV file or SQLite database.
5. Run `calendar-reconciler plan`. It lists every item as "create", because nothing is connected yet.

## Part 2: your own Google OAuth client

Google wants every program to identify itself. You make that identity (an "OAuth client") in your own Google
account; the Calendar API is free for normal use.

### The short way: Personal mode

Right when you are the only one who will use it. Only the Google account that makes the client can sign in with it,
and that can't be changed later.

1. Open <https://console.cloud.google.com/auth/overview/personal> with the Google account whose calendar you want.
2. Let it create a new project, or pick an earlier Personal mode project.
3. As application type choose **Desktop app**. Leave the "AI-powered agent" box empty.
4. Accept the terms and click **Continue**.
5. In the "OAuth client created" window click **Download JSON**. Do it now: Google shows the full secret only once.
6. Move the file into your folder and rename it `client_secret.json`. Don't share it or commit it to Git.
7. Turn on the API: open <https://console.cloud.google.com/flows/enableapi?apiid=calendar-json.googleapis.com>,
   check that the project from step 2 is selected at the top, and enable the Google Calendar API.

### The other way: an External app

Use this if other people will sign in too, or Personal mode isn't offered to you.

1. Create a project at <https://console.cloud.google.com/projectcreate>.
2. Turn on the Calendar API for it (step 7 above).
3. Open **Google Auth platform > Branding** and click **Get started**. Enter an app name and your email address, choose
   **External** as the audience, enter a contact address, accept the policy and click **Create**.
4. Open **Google Auth platform > Audience** and add your own address under **Test users**.
5. Open **Google Auth platform > Data Access**, click **Add or remove scopes**, and add
   `https://www.googleapis.com/auth/calendar.app.created`. If it is not in the table, paste it into the box for adding
   scopes by hand.
6. Open **Google Auth platform > Clients > Create client**, choose **Desktop app**, create it, and download the JSON
   file at once. Save it as `client_secret.json` in your folder.

While such an app is in "Testing", Google ends each sign-in after 7 days, and you have to run
`calendar-reconciler connect --sign-in` every week. **Publish app** on the Audience page lifts that. Google
may then show an "unverified app" warning; its
[help page](https://support.google.com/cloud/answer/13464323) says when verification is needed.

### Why this permission

`calendar.app.created` lets the tool make extra calendars and manage events on those. It can't read or change your
other calendars. Only if you set `allow_primary = true` does it ask for `calendar.events.owned` instead, which covers
events on every calendar you own (add that one in Data Access then).

## Part 3: connect

1. In your folder run `calendar-reconciler connect`. A browser opens.
2. Choose your account, and allow the access. The tab then says you can close it.
3. The tool creates a separate calendar with the title from your config. Its description holds a line in square
   brackets. Leave that line: it is how the tool recognizes the calendar.
4. Run `calendar-reconciler plan` and read it.
5. Run `calendar-reconciler apply`. Your events are in Google Calendar.
6. `client_secret.json` is only needed again to sign in again. Keep it somewhere safe.

**On a server without a browser:** log in with `ssh -L 8899:127.0.0.1:8899 you@server`, run
`calendar-reconciler connect --no-browser --port 8899` there, and open the address it prints on your own computer.

### Run it by itself

- macOS, Linux: `crontab -e`, then a line like
  `*/30 * * * * cd /path/to/folder && /path/to/.venv/bin/calendar-reconciler apply >> sync.log 2>&1`
- Windows: in Task Scheduler create a basic task that starts `C:\path\to\.venv\Scripts\calendar-reconciler.exe` with the
  argument `apply` and "Start in" set to your folder.

### Stop using it

Run `calendar-reconciler logout`, remove the app at <https://myaccount.google.com/connections>, and delete the
calendar in Google Calendar's settings if you don't want it any more.

## Part 4: the feed

1. Run `calendar-reconciler serve-ics` and leave it running.
2. In a second terminal, in the same folder, run `calendar-reconciler feed-url`.
3. Paste the address into a calendar app on the same computer that can subscribe to a web address.

The address is a password: anyone who has it can read the feed. If it got out, run
`calendar-reconciler feed-url --rotate` and restart `serve-ics`.

**For Google Calendar or your phone,** the feed must be reachable from the internet over https. Put a reverse proxy or
tunnel that provides https in front of `127.0.0.1:8765`, and set `public_url` in the config to its address, so that
`feed-url` prints the right one. Make sure the proxy doesn't keep full addresses in its log. In Google
Calendar on a computer: **Other calendars > + > From URL**. Or skip all that and import the file
from `calendar-reconciler export-ics`; an import is a one-time copy.

## Troubleshooting

| What you see | What to do |
|---|---|
| `calendar-reconciler: command not found` | Activate the virtual environment again (README) |
| "Access blocked" or `access_denied` in the browser | Personal mode: use the account that made the client. External: add your address under Test users |
| `not a client of type 'Desktop app'` | Make a new client and choose Desktop app |
| `HTTP 403 - accessNotConfigured` | The Calendar API is off in that project (part 2, step 7). Wait a few minutes after turning it on |
| `Google no longer accepts the saved sign-in` | `calendar-reconciler connect --sign-in`. Every 7 days? See "Testing" in part 2 |
| `Stopped: this would delete ...` | Look at `plan`. If the list is right, run `apply` with the option the message shows |
| `the linked calendar was not found` | Deleted, or you signed in to another account. `connect --new-calendar` starts a new one |
| `an earlier run stopped while creating the calendar` | Follow the message: link the calendar if it exists, otherwise make a new one |
| New computer, or the state folder is gone | Copy the Calendar ID from the calendar's settings, and with the same config run `connect --calendar-id ID` |
| `other users can read ...` | Run the `chmod` command from the message |
