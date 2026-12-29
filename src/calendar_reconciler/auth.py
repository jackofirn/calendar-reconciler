"""Signing in to Google with the user's own OAuth client. The token is only ever written to the user-only file."""
from __future__ import annotations

import errno
import json
from pathlib import Path

from .client import GoogleClient
from .errors import AuthError, ConfigError, ReconcilerError
from .state import State, read_private, write_private

# Only calendars this app made itself. It can't see or change any other calendar in the account.
SCOPE_OWN = "https://www.googleapis.com/auth/calendar.app.created"
# Needed only for allow_primary = true: events on every calendar the user owns.
SCOPE_PRIMARY = "https://www.googleapis.com/auth/calendar.events.owned"


def scope_for(allow_primary: bool) -> str:
    return SCOPE_PRIMARY if allow_primary else SCOPE_OWN


def sign_in(state: State, client_file: Path, *, allow_primary: bool, port: int = 0, browser: bool = True) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow
    try:
        config = json.loads(client_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ConfigError(f"can't read the OAuth client file {client_file} (docs/SETUP.md, part 2)") from None
    if not isinstance(config, dict) or "installed" not in config:
        raise ConfigError(f"{client_file} is not a client of type 'Desktop app' (docs/SETUP.md, part 2)")
    try:
        flow = InstalledAppFlow.from_client_config(config, [scope_for(allow_primary)],
                                                   autogenerate_code_verifier=True)
        creds = flow.run_local_server(
            host="127.0.0.1", port=port, open_browser=browser, timeout_seconds=600,
            access_type="offline", prompt="consent",
            authorization_prompt_message="Sign in to Google in your browser. If it did not open, visit:\n{url}\n",
            success_message="Signed in. You can close this tab and go back to the terminal.")
    except Exception as e:                    # the library's text may quote the answer, so only its type is shown
        if getattr(e, "errno", None) in (errno.EADDRINUSE, errno.EACCES):
            raise ReconcilerError(f"can't listen on port {port} for Google's answer; try another --port") from None
        raise AuthError(f"the Google sign-in did not finish ({type(e).__name__}). Start again.") from None
    if not creds.refresh_token:
        raise AuthError("Google gave no lasting sign-in. Start again.")
    write_private(state.token_file, creds.to_json())


def google_client(state: State, *, allow_primary: bool) -> GoogleClient:
    from google.auth.exceptions import GoogleAuthError, RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    text = read_private(state.token_file)
    if text is None:
        raise AuthError("not signed in to Google. Run: calendar-reconciler connect (docs/SETUP.md)")
    scope = scope_for(allow_primary)
    try:
        info = json.loads(text)
        creds = Credentials.from_authorized_user_info(info)
    except (ValueError, TypeError, AttributeError):
        raise AuthError("the saved sign-in is damaged. Run: calendar-reconciler connect --sign-in") from None
    if scope not in (creds.scopes or []):
        raise AuthError("allow_primary changed, which needs a different Google permission. "
                        "Run: calendar-reconciler connect --sign-in")
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError:
            raise AuthError(
                "Google no longer accepts the saved sign-in. Run: calendar-reconciler connect --sign-in\n"
                "If this happens every 7 days, your Google project is in Testing (docs/SETUP.md).") from None
        except GoogleAuthError as e:
            raise ReconcilerError(f"can't reach Google ({type(e).__name__})") from None
        write_private(state.token_file, creds.to_json())
    return GoogleClient(build("calendar", "v3", credentials=creds, cache_discovery=False))
