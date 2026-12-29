"""The real client library against made-up HTTP answers, and the sign-in with a fake flow. Nothing leaves the computer."""
import json
import os
import stat
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httplib2
import pytest
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from calendar_reconciler import ApiError, AuthError, ConfigError, auth
from calendar_reconciler.client import GoogleClient
from calendar_reconciler.state import State, write_private


class Http:
    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def request(self, uri, method="GET", body=None, headers=None, **kw):
        self.seen.append(SimpleNamespace(uri=uri, method=method, body=body, headers=headers))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, data, extra = (*answer, {})[:3]
        return httplib2.Response({"status": status, "content-type": "application/json", **extra}), json.dumps(data).encode()

    def close(self):
        pass


def client(*answers):
    http = Http(*answers)
    return GoogleClient(build("calendar", "v3", http=http, static_discovery=True)), http


def test_requests_carry_the_marker_filter_and_the_version():
    c, http = client((200, {"items": [{"id": "1"}], "nextPageToken": "p2"}), (200, {"items": [{"id": "2"}]}),
                     (200, {"id": "x"}), (204, {}))
    assert [e["id"] for e in c.list_events("cal@x", "calrec_source=me")] == ["1", "2"]
    assert "privateExtendedProperty=calrec_source%3Dme" in http.seen[0].uri and "pageToken=p2" in http.seen[1].uri
    c.update_event("cal@x", "x", {"summary": "S"}, '"7"')
    c.delete_event("cal@x", "x", '"8"')
    assert [(r.method, r.headers["If-Match"]) for r in http.seen[2:]] == [("PUT", '"7"'), ("DELETE", '"8"')]


def test_errors_are_understood():
    def error(status, reason, extra=None):
        return status, {"error": {"code": status, "message": "Nope", "errors": [{"reason": reason}]}}, extra or {}
    c, _ = client(error(403, "rateLimitExceeded"), error(403, "forbidden"), error(429, "x", {"retry-after": "9"}),
                  error(410, "deleted"), ConnectionResetError())
    caught = []
    for _ in range(5):
        with pytest.raises(ApiError) as e:
            c.get_event("c", "e")
        caught.append(e.value)
    assert [e.rate_limited for e in caught] == [True, False, True, False, False]
    assert caught[2].retry_after == 9 and caught[3].gone and caught[4].status == 0 and caught[4].temporary


# ---- the sign-in ----
def hours(n):
    """n hours from now, in the form the library keeps (UTC, no zone)."""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=n)


SECRETS = ("ACCESS-tok", "REFRESH-tok", "CLIENT-sec")


def creds(expires_in=1):
    return Credentials("ACCESS-tok", refresh_token="REFRESH-tok", client_id="id", client_secret="CLIENT-sec",
                       token_uri="https://oauth2.googleapis.com/token", scopes=[auth.SCOPE_OWN], expiry=hours(expires_in))


@pytest.fixture
def state(tmp_path):
    with State(tmp_path / "s") as s:
        yield s


@pytest.fixture
def client_file(tmp_path):
    path = tmp_path / "client_secret.json"
    path.write_text(json.dumps({"installed": {"client_id": "id", "client_secret": "CLIENT-sec",
                                              "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                                              "token_uri": "https://oauth2.googleapis.com/token"}}))
    return path


def test_sign_in_asks_for_little_and_keeps_the_token_private(state, client_file, monkeypatch, capfd):
    from google_auth_oauthlib.flow import InstalledAppFlow
    asked = {}

    def fake(self, **kw):
        asked.update(kw, scopes=self.oauth2session.scope, pkce=self.autogenerate_code_verifier)
        return creds()
    monkeypatch.setattr(InstalledAppFlow, "run_local_server", fake)
    auth.sign_in(state, client_file, allow_primary=False)
    assert asked["scopes"] == [auth.SCOPE_OWN] and asked["host"] == "127.0.0.1" and asked["pkce"]
    assert "REFRESH-tok" in state.token_file.read_text()
    if os.name == "posix":
        assert stat.S_IMODE(state.token_file.stat().st_mode) == 0o600
        assert stat.S_IMODE(state.folder.stat().st_mode) == 0o700
    assert not any(s in "".join(capfd.readouterr()) for s in SECRETS)
    auth.google_client(state, allow_primary=False)
    with pytest.raises(AuthError, match="allow_primary changed"):
        auth.google_client(state, allow_primary=True)


def test_failures_never_quote_the_secrets(state, client_file, monkeypatch):
    from google_auth_oauthlib.flow import InstalledAppFlow

    def fail(self, **kw):
        raise ValueError(" ".join(SECRETS))
    monkeypatch.setattr(InstalledAppFlow, "run_local_server", fail)
    with pytest.raises(AuthError) as first:
        auth.sign_in(state, client_file, allow_primary=False)

    def dead(self, request):
        raise RefreshError(" ".join(SECRETS))
    monkeypatch.setattr(Credentials, "refresh", dead)
    write_private(state.token_file, creds(expires_in=-24).to_json())
    with pytest.raises(AuthError, match="7 days") as second:
        auth.google_client(state, allow_primary=False)
    assert not any(s in str(e.value) for s in SECRETS for e in (first, second))


def test_a_refreshed_token_is_saved(state, monkeypatch):
    def refresh(self, request):
        self.token, self.expiry = "NEW-tok", hours(1)
    monkeypatch.setattr(Credentials, "refresh", refresh)
    write_private(state.token_file, creds(expires_in=-24).to_json())
    auth.google_client(state, allow_primary=False)
    assert "NEW-tok" in state.token_file.read_text() and "REFRESH-tok" in state.token_file.read_text()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_a_token_others_can_read_is_refused(state):
    write_private(state.token_file, creds().to_json())
    state.token_file.chmod(0o644)
    with pytest.raises(ConfigError, match="chmod 600"):
        auth.google_client(state, allow_primary=False)


def test_wrong_kind_of_client_file(state, tmp_path):
    (tmp_path / "web.json").write_text('{"web": {}}')
    with pytest.raises(ConfigError, match="Desktop app"):
        auth.sign_in(state, tmp_path / "web.json", allow_primary=False)
