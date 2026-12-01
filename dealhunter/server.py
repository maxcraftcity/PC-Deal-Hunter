"""The Mac side of the iPhone app (Phase 8a): a small private web server.

It listens on 127.0.0.1 only, never 0.0.0.0, and `tailscale serve` publishes it to your own tailnet (see phone.py). It serves the
phone's page (app/mobile.html) and a JSON API, POST /api/<method>, that calls the same Api methods the Mac window uses, but only
the ones in METHODS. eBay keys, the alert inbox, automatic checks and phone access itself stay Mac-only, and no answer ever holds
a key or a password.

Every API call needs a paired phone's cookie and the X-DealHunter header (a page on another site can't send it without asking first,
and this server never says yes). If Tailscale says which user is asking (Tailscale-User-Login), it must be the Mac's own user.
Bodies are limited to 1 MB, slow requests time out after 10 seconds, and answers are gzipped.

Runs without a window: the app's own program with --serve, as a LaunchAgent, so the phone works while the app is closed. It also
holds the keep-awake process when that setting is on."""
from __future__ import annotations

import gzip
import hashlib
import inspect
import json
import os
import signal
import subprocess
import threading
import time
import traceback
from datetime import datetime
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from dealhunter import phone as ph
from dealhunter.config import ROOT, app_version
from dealhunter.ebay import write_private

MAX_BODY = 1 << 20                        # 1 MB
TIMEOUT = 10                              # seconds
LOG, LOG_LINES = "server.log", 500
APP_DIR = ROOT / "app"
WEB_DIRS = (APP_DIR, ROOT / "build")      # the app's own files, then (run from the project folder) what ./build_app.sh draws
COOKIE_DAYS = 400
HTML, JS, PNG = "text/html; charset=utf-8", "text/javascript; charset=utf-8", "image/png"
# iPhone launch screens: pixels wide and high, then the screen in points and its scale. build_app.sh draws one per size and
# mobile.html names each one for its screen.
LAUNCH = ((1320, 2868, 440, 956, 3), (1260, 2736, 420, 912, 3), (1206, 2622, 402, 874, 3), (1290, 2796, 430, 932, 3),
          (1179, 2556, 393, 852, 3), (1284, 2778, 428, 926, 3), (1170, 2532, 390, 844, 3), (1125, 2436, 375, 812, 3),
          (1242, 2688, 414, 896, 3), (828, 1792, 414, 896, 2), (750, 1334, 375, 667, 2))
# What the phone can load without being paired: the page and its files. They hold no results.
# The page and the service worker carry the build ({{BUILD}}), so the phone can tell when the Mac has a newer one.
STATIC = {"/": ("mobile.html", HTML), "/pair": ("mobile.html", HTML),
          "/manifest.webmanifest": ("mobile/manifest.webmanifest", "application/manifest+json"),
          "/sw.js": ("mobile/sw.js", JS),
          "/apple-touch-icon.png": ("mobile/icon-180.png", PNG),
          **{f"/icons/icon-{n}.png": (f"mobile/icon-{n}.png", PNG) for n in (180, 192, 512)},
          **{f"/launch/{w}x{h}.png": (f"mobile/launch-{w}x{h}.png", PNG) for w, h, *_ in LAUNCH}}
SHELL = ("mobile.html", "mobile/sw.js", "mobile/manifest.webmanifest")     # what the build id is made from
TEMPLATED = ("mobile.html", "mobile/sw.js")
HEADERS = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
           "Content-Security-Policy": "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                                      "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"}
# Settings the phone may change: what to look for, and which alerts and quiet hours (shared with the Mac's pop-ups).
# The rest (the Mac's own pop-ups, Also send alerts to my iPhone, automatic checks, keep-awake) are changed on the Mac.
PHONE_SETTINGS = frozenset({"budget_usd", "include_tax", "min_gpu_vram_gb", "ram_gb", "storage_tb", "include_plain_used", "zip",
                            "gpu_nvidia", "gpu_amd", "notify_watch", "notify_saved", "notify_build", "quiet_hours"})


def _save_settings(api, s):
    if not isinstance(s, dict) or not s:
        return {"error": "Those settings couldn't be read."}
    if set(s) - PHONE_SETTINGS:
        return {"error": "That setting can only be changed on the Mac."}
    return api.save_settings(s)


# Everything the phone can call, and nothing else. Mac-only on purpose: save_keys, test_keys, quota, save_inbox, test_inbox,
# remove_inbox, open_link, open_report, export_build (it uses the Mac's clipboard and Finder), notifications, automatic checks,
# and every phone_* method (phone access, pairing, keep-awake).
METHODS = {
    "get_state": lambda api: api.phone_state(),
    "start": lambda api, kind, args=None: api.start(kind, args),
    "status": lambda api: api.status(),
    "cancel": lambda api: api.cancel(),
    "store_deals": lambda api, force=False: api.store_deals(bool(force)),
    "watchlist": lambda api: api.watchlist(),
    "add_watch": lambda api, form: api.add_watch(form),
    "remove_watch": lambda api, wid: api.remove_watch(wid),
    "save_item": lambda api, entry: api.save_item(entry),
    "unsave_item": lambda api, key: api.unsave_item(key),
    "remove_ended": lambda api: api.remove_ended(),
    "recheck_saved": lambda api, force=False: api.recheck_saved(bool(force)),
    "clear_alerts": lambda api: api.clear_alerts(),
    "export_text": lambda api, how, build, label="", when="": api.export_text(how, build, label, when),
    "save_settings": _save_settings,
}
# The same, for things that belong to the phone asking (its notifications and its badge). The phone is the one its cookie
# belongs to, never one named in the request.
WITH_PHONE = {
    "push_status": lambda api, p: api.push_status(p["id"]),
    "push_on": lambda api, p, sub: api.push_on(p["id"], sub),
    "push_off": lambda api, p: api.push_off(p["id"]),
    "push_test": lambda api, p: api.push_test(p["id"]),
    "alerts_seen": lambda api, p: api.alerts_seen(p["id"]),
}


def web_file(name: str) -> bytes | None:
    for d in WEB_DIRS:
        try:
            return (d / name).read_bytes()
        except OSError:
            continue
    return None


def build_id() -> str:
    """The VERSION, plus a short fingerprint of the phone's page, service worker and manifest. It changes with every new
    version, and with any change to those files, so the phone never keeps showing an old page."""
    h = hashlib.sha256()
    for name in SHELL:
        h.update(web_file(name) or b"")
    return f"{app_version() or '0.0.0'}+{h.hexdigest()[:10]}"


def log(data: Path, line: str) -> None:
    """One line in server.log (the last LOG_LINES are kept). Never holds a request's headers, cookies, codes or bodies."""
    try:
        p = data / LOG
        old = p.read_text().splitlines() if p.exists() else []
        write_private(p, "\n".join((old + [f"{datetime.now():%Y-%m-%d %H:%M:%S}  {line}"])[-LOG_LINES:]) + "\n")
    except OSError:
        pass


class Awake:
    """Settings > iPhone > Keep this Mac awake while plugged in: a `caffeinate -i -s` process while the setting is on (-s only
    works on power). -w ties it to this process, so it ends with the server even if the server is stopped abruptly."""

    def __init__(self, want, popen=subprocess.Popen, pid: int | None = None):
        self.want, self.popen, self.pid, self.proc = want, popen, pid or os.getpid(), None

    def on(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def tick(self):
        try:
            want = bool(self.want())
        except Exception:  # noqa: BLE001 - a damaged settings file just means no
            want = False
        if want and not self.on():
            try:
                self.proc = self.popen(["caffeinate", "-i", "-s", "-w", str(self.pid)], stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                self.proc = None
        elif not want and self.proc is not None:
            self.stop()

    def stop(self):
        p, self.proc = self.proc, None
        if p is not None and p.poll() is None:
            p.terminate()
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int, api, store: ph.PhoneStore, data: Path, awake: Awake | None = None):
        super().__init__((ph.HOST, port), Handler)       # 127.0.0.1 only; there is no way to ask for another address
        self.api, self.store, self.data = api, store, data
        self.awake = awake or Awake(lambda: False)
        self.port = self.server_address[1]

    def hosts(self) -> set[str]:
        """The Host (and Origin) names this server answers to: its tailnet name, and 127.0.0.1 for the Mac's own checks."""
        h = {f"{ph.HOST}:{self.port}", f"localhost:{self.port}"}
        name = str(self.store.load().get("host") or "").lower()
        return h | {name, name + ":443"} if name else h


class Handler(BaseHTTPRequestHandler):
    server: Server
    server_version, sys_version = "PCDealHunter", ""
    protocol_version = "HTTP/1.1"
    timeout = TIMEOUT                     # each read of a slow request gives up after this

    def log_message(self, format, *args):  # noqa: A002 - requests are never logged
        pass

    # ------------------------------------------------------------ answering
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        gz = len(body) > 512 and "gzip" in (self.headers.get("Accept-Encoding") or "").lower()
        if gz:
            body = gzip.compress(body, 6)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Vary", "Accept-Encoding")
        if gz:
            self.send_header("Content-Encoding", "gzip")
        for k, v in {**HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj, extra: dict | None = None):
        self._send(code, json.dumps(obj, separators=(",", ":")).encode(), "application/json; charset=utf-8",
                   {"Cache-Control": "no-store", **(extra or {})})

    def _refuse(self, code: int, why: str, **more):
        self.close_connection = True      # anything left unread in the request must not be taken for the next one
        self._json(code, {"error": why, **more})

    # ------------------------------------------------------------ checks for every request
    def _allowed(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        if host not in self.server.hosts():
            self._refuse(403, "This address isn't allowed.")
            return False
        if self.headers.get("Tailscale-Funnel-Request"):
            self._refuse(403, "PC Deal Hunter only answers devices on your own tailnet.")
            return False
        login = self.headers.get("Tailscale-User-Login")
        if login is not None:
            owner = str(self.server.store.load().get("user") or "")
            if not owner or login.strip().lower() != owner.strip().lower():
                self._refuse(403, "This Mac only answers devices signed in to its own Tailscale account.")
                return False
        return True

    def _same_site(self) -> bool:
        site = self.headers.get("Sec-Fetch-Site")
        if site and site not in ("same-origin", "none"):
            return False
        origin = self.headers.get("Origin")
        return origin is None or urlsplit(origin).netloc.lower() in self.server.hosts()

    def _token(self) -> str:
        raw = self.headers.get("Cookie")
        if not raw:
            return ""
        try:
            c = cookies.SimpleCookie()
            c.load(raw)
        except cookies.CookieError:
            return ""
        m = c.get(ph.COOKIE)
        return m.value if m else ""

    def _body(self):
        """The JSON object sent, or None after refusing the request."""
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            self._refuse(415, "Send JSON.")
            return None
        if self.headers.get("Transfer-Encoding"):
            self._refuse(411, "Send the request's length.")
            return None
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            self._refuse(411, "Send the request's length.")
            return None
        if n < 0:
            self._refuse(400, "That request couldn't be read.")
            return None
        if n > MAX_BODY:
            self._refuse(413, "That request is too big.")
            return None
        buf, end = bytearray(), time.monotonic() + TIMEOUT
        try:
            while len(buf) < n:
                if time.monotonic() > end:
                    raise TimeoutError
                chunk = self.rfile.read1(min(65536, n - len(buf)))
                if not chunk:
                    break
                buf += chunk
        except (TimeoutError, OSError):
            self.close_connection = True
            return None
        try:
            body = json.loads(bytes(buf) or b"{}")
        except ValueError:
            body = None
        if len(buf) < n or not isinstance(body, dict):
            self._refuse(400, "That request couldn't be read.")
            return None
        return body

    # ------------------------------------------------------------ routes
    def do_GET(self):  # noqa: N802
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if path == "/healthz":
            return self._json(200, {"ok": True, "awake": self.server.awake.on(), "build": build_id()})
        f = STATIC.get(path)
        body = web_file(f[0]) if f else None
        if body is None:
            return self._json(404, {"error": "Not found."})
        if f[0] in TEMPLATED:
            body = body.replace(b"{{BUILD}}", build_id().encode())
        extra = {"Cache-Control": "no-cache"}
        if f[0] == "mobile/sw.js":
            extra["Service-Worker-Allowed"] = "/"
        self._send(200, body, f[1], extra)

    def do_POST(self):  # noqa: N802
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            return self._refuse(404, "Not found.")
        if self.headers.get("X-DealHunter") != "1" or not self._same_site():
            return self._refuse(403, "That request didn't come from PC Deal Hunter's page.")
        body = self._body()
        if body is None:
            return
        name = path[len("/api/"):]
        if name == "pair":
            return self._pair(body)
        p = self.server.store.phone_for(self._token())
        if not p:
            return self._json(401, {"error": "This phone isn't paired with your Mac.", "paired": False})
        args = body.get("args", [])
        fn, first = (METHODS[name], (self.server.api,)) if name in METHODS else \
            (WITH_PHONE[name], (self.server.api, p)) if name in WITH_PHONE else (None, ())
        if not fn:
            return self._json(404, {"error": "That isn't available on the phone."})
        try:
            if not isinstance(args, list) or len(args) > 4:
                raise TypeError
            inspect.signature(fn).bind(*first, *args)
        except TypeError:
            return self._json(400, {"error": "That request couldn't be read."})
        try:
            out = fn(*first, *args)
        except Exception as e:  # noqa: BLE001 - logged, answered plainly
            log(self.server.data, f"{name} failed: {type(e).__name__}")
            try:
                (self.server.data / "error.log").write_text(traceback.format_exc())
            except OSError:
                pass
            return self._json(500, {"error": "Something went wrong on the Mac."})
        self.server.store.seen(p["id"])
        self._json(200, {"ok": True} if out is None else out)

    def _pair(self, body: dict):
        where = {"home": " (Home Screen)", "safari": " (Safari)"}.get(body.get("app"), "")     # iOS keeps the two apart
        token, why = self.server.store.pair(body.get("code"), ph.phone_name(self.headers.get("User-Agent", "")) + where)
        if not token:
            return self._json(403, {"error": why})
        log(self.server.data, "paired a phone")
        self._json(200, {"ok": True}, {"Set-Cookie": f"{ph.COOKIE}={token}; Path=/; Max-Age={COOKIE_DAYS * 86400}; Secure; HttpOnly; SameSite=Strict"})


def run(api, data: Path, wanted=lambda: False, tailscale: ph.Tailscale | None = None, ready=None) -> int:
    """`--serve`: serve until stopped. Uses the port in phone.json; if that's taken, picks another, saves it, and points the
    Tailscale address at it."""
    store = ph.PhoneStore(data / "phone.json")
    d = store.load()
    try:
        srv = Server(d["port"] or 0, api, store, data, Awake(wanted))
    except OSError:
        srv = Server(0, api, store, data, Awake(wanted))
    if srv.port != d["port"]:
        store.setup(port=srv.port)
        if d.get("published"):
            why = (tailscale or ph.Tailscale()).serve_on(srv.port)
            log(data, f"moved to port {srv.port}" + (f"; {why}" if why else ""))
    log(data, f"started on {ph.HOST}:{srv.port}")
    stop = threading.Event()

    def tick():
        while not stop.wait(5):
            srv.awake.tick()
    srv.awake.tick()
    threading.Thread(target=tick, daemon=True).start()
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=srv.shutdown, daemon=True).start())
    if ready:
        ready(srv)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        stop.set()
        srv.awake.stop()
        srv.server_close()
        log(data, "stopped")
    return 0
