"""A small web page server for this computer only. Standard library, nothing to install.

    ui = App("My tool", nav=[("/", "Home")])

    @ui.page("/")
    def home(req):
        return "<p>Hello</p>"          # the body; layout, styles and headers are added

    ui.serve(8000)

It listens on 127.0.0.1, answers only when it is opened under that name, and refuses forms sent from other sites.
"""
from __future__ import annotations

import secrets
import threading
import urllib.parse
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import HTTP
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 60_000_000
CSS = """
:root{--bg:#f6f7f9;--card:#fff;--ink:#17202b;--dim:#5a6676;--line:#dde2e8;--main:#1f5fbf;--onmain:#fff;--ok:#0b7a43;--okbg:#dcf5e7;
--bad:#a32b1e;--badbg:#fdeae7;--warn:#7a5000;--warnbg:#fff2d3;--field:#fff}
@media(prefers-color-scheme:dark){:root{--bg:#12161c;--card:#1b2129;--ink:#e7ebf0;--dim:#9ba6b4;--line:#323b47;--main:#8db8ff;
--onmain:#0d1b30;--ok:#6fdda2;--okbg:#143a27;--bad:#ff9d90;--badbg:#45201b;--warn:#ffd27a;--warnbg:#40300f;--field:#12161c}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main,header>div{max-width:960px;margin:auto;padding:0 16px}main{padding-bottom:48px}
header{background:var(--card);border-bottom:1px solid var(--line)}header>div{display:flex;flex-wrap:wrap;gap:6px 22px;align-items:center;padding-block:12px}
header b{font-size:18px}nav{display:flex;flex-wrap:wrap;gap:4px}nav a{padding:6px 12px;border-radius:8px;color:var(--ink);text-decoration:none}
nav a:hover{background:var(--bg)}nav a[aria-current]{background:var(--main);color:var(--onmain)}
h1{font-size:26px;line-height:1.25;margin:28px 0 6px}h2{font-size:18px;margin:0 0 10px}p{margin:0 0 12px}a{color:var(--main)}
.lead,.dim{color:var(--dim)}small{color:var(--dim)}.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;margin-top:18px}
.ok{background:var(--okbg);color:var(--ok)}.bad{background:var(--badbg);color:var(--bad)}.warn{background:var(--warnbg);color:var(--warn)}
.msg{border-radius:10px;padding:12px 16px;margin-top:18px;white-space:pre-line}.tag{display:inline-block;padding:1px 10px;border-radius:99px;font-size:13px;font-weight:600;background:var(--line);white-space:nowrap}
.tag.ok{background:var(--okbg)}.tag.bad{background:var(--badbg)}.tag.warn{background:var(--warnbg)}
label{display:block;font-weight:600;margin-bottom:12px}label small{display:block;font-weight:400}label.check{display:flex;gap:8px;align-items:center;font-weight:400}
input:not([type=checkbox]):not([type=radio]),select,textarea{display:block;width:100%;margin-top:4px;padding:9px 11px;border:1px solid var(--line);border-radius:8px;background:var(--field);color:var(--ink);font:inherit}
textarea{min-height:110px}.mono,pre,code{font-family:ui-monospace,Consolas,monospace;font-size:14px}pre{overflow-x:auto;background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:12px;margin:0 0 12px;white-space:pre-wrap;overflow-wrap:anywhere}
button,.button{display:inline-block;border:1px solid var(--main);background:var(--main);color:var(--onmain);border-radius:8px;padding:9px 18px;font:inherit;font-weight:600;cursor:pointer;text-decoration:none}
button.quiet,.button.quiet{background:transparent;color:var(--main)}button.small{padding:4px 12px;font-size:14px}form.inline{display:inline}
:focus-visible{outline:3px solid var(--main);outline-offset:2px}.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:0 16px;align-items:start}
.bar{display:flex;flex-wrap:wrap;gap:10px;align-items:center}.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%}
th{font-size:13px;color:var(--dim);font-weight:600}th,td{text-align:left;padding:9px 12px 9px 0;border-top:1px solid var(--line);vertical-align:top}thead th{border-top:0}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}.done{color:var(--dim);text-decoration:line-through}ol.steps li{margin-bottom:8px}
footer{color:var(--dim);font-size:14px;margin-top:28px}
"""


class Refused(Exception):
    """A problem to show to the person at the top of the page."""


@dataclass
class Request:
    path: str
    query: dict[str, list[str]] = field(default_factory=dict)
    form: dict[str, list[str]] = field(default_factory=dict)
    files: dict[str, tuple[str, bytes]] = field(default_factory=dict)

    def get(self, name: str, default: str = "") -> str:
        return (self.form.get(name) or self.query.get(name) or [default])[0]

    def all(self, name: str) -> list[str]:
        return self.form.get(name) or self.query.get(name) or []


@dataclass
class Download:
    name: str
    data: bytes
    kind: str = "application/octet-stream"


@dataclass
class Go:
    """Open another page, with a message at its top."""
    path: str
    message: str = ""
    good: bool = True


def options(choices, chosen: str = "") -> str:
    """<option> tags from [(value, label), ...]."""
    return "".join(f'<option value="{escape(str(v))}"{" selected" if str(v) == chosen else ""}>{escape(str(label))}</option>'
                   for v, label in choices)


def text_input(name: str, label: str, value: str = "", hint: str = "", **attributes) -> str:
    extra = "".join(f' {k.rstrip("_").replace("_", "-")}="{escape(str(v))}"' if v is not True else f" {k}" for k, v in attributes.items()
                    if v not in (None, False))
    return (f'<label>{escape(label)}{f"<small>{escape(hint)}</small>" if hint else ""}'
            f'<input name="{escape(name)}" value="{escape(value)}"{extra}></label>')


class App:
    def __init__(self, title: str, nav=(), footer: str = "", banner: str = ""):
        self.title, self.nav, self.footer, self.banner = title, list(nav), footer, banner
        self._get, self._post, self._notes = {}, {}, {}

    def page(self, path: str):
        return lambda f: self._get.setdefault(path, f)

    def action(self, path: str):
        return lambda f: self._post.setdefault(path, f)

    def layout(self, body: str, path: str = "/", note: tuple[str, bool] | None = None, script: str = "", nonce: str = "") -> str:
        links = "".join(f'<a href="{escape(p)}"{" aria-current=page" if p == path else ""}>{escape(label)}</a>' for p, label in self.nav)
        said = f'<div class="msg {"ok" if note[1] else "bad"}" role="status">{escape(note[0])}</div>' if note else ""
        banner = f'<div class="msg warn">{escape(self.banner)}</div>' if self.banner else ""
        return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
                f'<title>{escape(self.title)}</title><link rel="icon" href="data:,"><style>{CSS}</style></head><body>'
                f'<header><div><b>{escape(self.title)}</b><nav>{links}</nav></div></header><main>{banner}{said}{body}'
                f'<footer>{escape(self.footer)}</footer></main>'
                + (f'<script nonce="{nonce}">{script}</script>' if script else "") + "</body></html>")

    def answer(self, method: str, req: Request):
        """(status, headers, data) for one request. Tests can call it without a network."""
        handler = (self._post if method == "POST" else self._get).get(req.path)
        nonce, status, script, note = secrets.token_urlsafe(12), 200, "", self._notes.pop(req.get("note"), None)
        if handler is None:
            status, result = 404, "<h1>There is no such page</h1><p><a href='/'>Back to the start</a></p>"
        else:
            try:
                result = handler(req)
            except Refused as e:
                if method == "POST" and req.get("back", req.path) in self._get:
                    result = Go(req.get("back", req.path), str(e), False)
                else:
                    status, note, result = 400, (str(e), False), "<p class='card'><a href='/'>Back to the start</a></p>"
        if isinstance(result, Go):
            target = result.path
            if result.message:
                key = secrets.token_urlsafe(6)
                self._notes[key] = (result.message, result.good)
                while len(self._notes) > 50:
                    self._notes.pop(next(iter(self._notes)))
                target += ("&" if "?" in target else "?") + "note=" + key
            return 303, {"Location": target}, b""
        if isinstance(result, Download):
            name = urllib.parse.quote(result.name)
            return 200, {"Content-Type": result.kind, "Content-Disposition": f"attachment; filename*=UTF-8''{name}"}, result.data
        if isinstance(result, tuple):
            result, script = result
        policy = f"default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'; script-src 'nonce-{nonce}'"
        return status, {"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": policy}, \
            self.layout(result, req.path, note, script, nonce).encode()

    def server(self, port: int) -> ThreadingHTTPServer:
        ui, lock = self, threading.Lock()              # one request at a time: the tools below it aren't built for more

        class Handler(BaseHTTPRequestHandler):
            timeout = 60

            def do_GET(self):
                self._handle("GET")

            def do_POST(self):
                self._handle("POST")

            def _handle(self, method):
                host = self.headers.get("Host", "")
                if host.rsplit(":", 1)[0] not in ("127.0.0.1", "localhost"):
                    return self._send(403, {}, b"Open this page as http://127.0.0.1")
                url = urllib.parse.urlsplit(self.path)
                req = Request(url.path, urllib.parse.parse_qs(url.query))
                if method == "POST":
                    if self.headers.get("Origin") != f"http://{host}":
                        return self._send(403, {}, b"This form came from another site.")
                    size = self.headers.get("Content-Length", "")
                    if not size.isdigit() or int(size) > MAX_BODY:
                        self.close_connection = True
                        return self._send(413, {}, b"That file is too big.")
                    read_form(req, self.headers.get("Content-Type", ""), self.rfile.read(int(size)))
                with lock:
                    try:
                        status, headers, data = ui.answer(method, req)
                    except Exception as e:  # noqa: BLE001 - show it on the page instead of a dead connection
                        self.log_error("%s: %s", type(e).__name__, "problem while making the page")
                        status, headers = 500, {"Content-Type": "text/html; charset=utf-8"}
                        data = ui.layout("<p class='card'><a href='/'>Back to the start</a></p>", note=(f"Something went wrong ({type(e).__name__}).", False)).encode()
                self._send(status, headers, data)

            def _send(self, status, headers, data):
                self.send_response(status)
                base = {"Content-Type": "text/plain; charset=utf-8", "Content-Length": str(len(data)), "Cache-Control": "no-store",
                        "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"}
                for k, v in {**base, **headers}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def log_request(self, *args):
                pass

        return ThreadingHTTPServer(("127.0.0.1", port), Handler)

    def serve(self, port: int) -> int:
        try:
            server = self.server(port)
        except OSError:
            print(f"Port {port} is in use. Pick another one with --port {port + 1}.")
            return 1
        print(f"{self.title}: http://127.0.0.1:{server.server_port}/  (Ctrl+C stops it)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0


def read_form(req: Request, kind: str, data: bytes) -> None:
    if kind.startswith("multipart/form-data"):
        message = BytesParser(policy=HTTP).parsebytes(b"Content-Type: " + kind.encode("latin-1") + b"\r\n\r\n" + data)
        for part in message.iter_parts():
            name, filename = part.get_param("name", header="content-disposition"), part.get_filename()
            body = part.get_payload(decode=True) or b""
            if filename is not None:
                if filename or body:
                    req.files[name] = (filename, body)
            elif name:
                req.form.setdefault(name, []).append(body.decode("utf-8", "replace"))
    else:
        req.form = urllib.parse.parse_qs(data.decode("utf-8", "replace"), keep_blank_values=True)
