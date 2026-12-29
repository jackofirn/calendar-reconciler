"""The page server: who may talk to it, and that uploads arrive unchanged."""
import http.client
import threading

import pytest

from calendar_reconciler.webui import App, Download, Go, Refused


@pytest.fixture
def port():
    ui = App("Test", nav=[("/", "Home")])
    ui.page("/")(lambda req: "<p>hello</p>")
    ui.action("/echo")(lambda req: Download("a.bin", req.files["f"][1]))
    ui.action("/go")(lambda req: Go("/", "<b>saved</b>"))

    @ui.action("/no")
    def no(req):
        raise Refused("not today")
    server = ui.server(0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_port
    server.shutdown()
    server.server_close()


def ask(port, method, path, body=None, **headers):
    con = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    con.request(method, path, body, {k.replace("_", "-"): v for k, v in headers.items()})
    r = con.getresponse()
    return r.status, r.headers, r.read()


def test_page_and_missing_page(port):
    status, headers, body = ask(port, "GET", "/")
    assert status == 200 and b"hello" in body and "script-src 'nonce-" in headers["Content-Security-Policy"]
    assert ask(port, "GET", "/nothing")[0] == 404


def test_other_names_and_other_sites_are_refused(port):
    assert ask(port, "GET", "/", Host="evil.example")[0] == 403
    assert ask(port, "POST", "/go", "")[0] == 403
    assert ask(port, "POST", "/go", "", Origin="http://evil.example")[0] == 403


def test_message_is_shown_once_and_escaped(port):
    own = f"http://127.0.0.1:{port}"
    status, headers, _ = ask(port, "POST", "/go", "", Origin=own)
    assert status == 303
    assert b"&lt;b&gt;saved" in ask(port, "GET", headers["Location"])[2]
    assert b"saved" not in ask(port, "GET", headers["Location"])[2]
    status, _, body = ask(port, "POST", "/no", "", Origin=own)
    assert status == 400 and b"not today" in body


def test_upload_keeps_every_byte(port):
    data = bytes(range(256)) + b"\r\n--x\r\n\r\n"
    body = b'--BOUND\r\nContent-Disposition: form-data; name="f"; filename="a.bin"\r\nContent-Type: application/octet-stream\r\n\r\n' + data + b"\r\n--BOUND--\r\n"
    assert ask(port, "POST", "/echo", body, Origin=f"http://127.0.0.1:{port}",
               Content_Type="multipart/form-data; boundary=BOUND")[2] == data
