"""Settings > iPhone: phone access through Tailscale (Phase 8a).

The Mac runs a small private server (dealhunter/server.py) on 127.0.0.1 only, as a LaunchAgent (the app's own program with
--serve, so it works while the app is closed), and `tailscale serve` publishes it to your own tailnet at
https://<mac>.<tailnet> (its MagicDNS name), with a real certificate. Never Funnel (which would make it public), never 0.0.0.0.

Pairing is a second lock on top of Tailscale: a one-time code, shown on the Mac as a QR code and good for 10 minutes, gives a phone
a long random token in a cookie. The Mac keeps only hashes of codes and tokens.

Turning phone access off removes everything it set up: the Tailscale address, the LaunchAgent (which also ends the keep-awake
process), the paired phones and any code."""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import shutil
import socket
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from dealhunter.ebay import write_private
from dealhunter.schedule import Agent, _run, copy_problem, last_line

HOST = "127.0.0.1"                        # the only address the server ever listens on
LABEL = "local.pcdealhunter.serve"
PLIST = LABEL + ".plist"
TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
# The only pages Settings > iPhone opens (fixed addresses, nothing from outside the app)
FIXES = {"dns": "https://login.tailscale.com/admin/dns", "download": "https://tailscale.com/download/mac",
         "battery": "x-apple.systempreferences:com.apple.Battery-Settings.extension"}
COOKIE = "dh_phone"
CODE_MINUTES = 10
CODE_TRIES = 5                            # wrong codes before the code is cancelled
MAX_PHONES = 5
ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"   # no 0/O or 1/I/L, so a typed code is easy to get right
SEEN_EVERY = 600                          # seconds between updates of a phone's "last used"


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(d: datetime) -> str:
    return d.isoformat(timespec="seconds")


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def tidy_code(code) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(code or "").upper())[:16]


def job(exe: str) -> dict:
    """The LaunchAgent: starts at login and is restarted if it stops, so the phone can always reach the Mac."""
    return {"Label": LABEL, "ProgramArguments": [exe, "--serve"], "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
            "ProcessType": "Standard"}


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


def port_free(port) -> bool:
    if not isinstance(port, int) or not 1024 <= port <= 65535:
        return False
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind((HOST, port))
        return True
    except OSError:
        return False


def ping(port, timeout: float = 1.5) -> dict | None:
    """The server's health answer ({"ok": true, "awake": ...}), or None if it isn't answering."""
    if not isinstance(port, int):
        return None
    try:
        c = http.client.HTTPConnection(HOST, port, timeout=timeout)
        c.request("GET", "/healthz", headers={"Host": f"{HOST}:{port}"})
        r = c.getresponse()
        body = r.read(4096)
        c.close()
        d = json.loads(body) if r.status == 200 else None
        return d if isinstance(d, dict) and d.get("ok") else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def qr_path(text: str, border: int = 4) -> dict:
    """A QR code as one SVG path (one rectangle per run of dark modules), so the window can draw it with
    createElementNS and setAttribute, never as markup. size includes the white border that scanners need."""
    import segno
    rows = [list(r) for r in segno.make(text, error="m", micro=False).matrix]
    d = []
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            if row[x]:
                start = x
                while x < len(row) and row[x]:
                    x += 1
                d.append(f"M{start + border} {y + border}h{x - start}v1h-{x - start}z")
            else:
                x += 1
    return {"size": len(rows) + 2 * border, "d": "".join(d)}


def phone_name(user_agent: str) -> str:
    ua = str(user_agent or "")
    for word in ("iPhone", "iPad", "Android"):
        if word in ua:
            return word
    return "Mac" if "Macintosh" in ua else "Phone"


# ---------------------------------------------------------------- Tailscale

def checklist(st: dict) -> list[dict]:
    """What phone access needs from Tailscale, each with a plain fix. ok is None for a step that can't be checked until the
    one above it is done."""
    out = []

    def add(key, ok, text, fix="", link=""):
        out.append({"key": key, "ok": ok, "text": text, "fix": fix if ok is False else "", "link": link if ok is False else ""})
    installed = bool(st.get("cli"))
    add("installed", installed, "Tailscale is installed on this Mac",
        "Install Tailscale on this Mac (tailscale.com/download or the Mac App Store), open it and sign in.", "download")
    state = st.get("state", "")
    running = installed and state == "Running"
    fixes = {"NeedsLogin": "Click the Tailscale icon in the menu bar and sign in, with the same account you'll use on the iPhone.",
             "NeedsMachineAuth": "This Mac is waiting to be approved. Approve it on the Machines page of the Tailscale admin console.",
             "Stopped": "Click the Tailscale icon in the menu bar and turn on Connect.",
             "Starting": "Tailscale is still starting. Wait a moment, then check again."}
    add("signed_in", running if installed else None, "Tailscale is connected and signed in",
        fixes.get(state, "Open Tailscale from your Applications folder, then sign in."))
    add("magicdns", bool(st.get("magicdns")) if running else None, "MagicDNS is on",
        "In the Tailscale admin console, open DNS and click Enable MagicDNS.", "dns")
    add("https", bool(st.get("https")) if running else None, "HTTPS certificates are on",
        "In the Tailscale admin console, open DNS, scroll down to HTTPS Certificates and click Enable HTTPS.", "dns")
    return out


class Tailscale:
    """The Tailscale command: what's set up, and publishing the server at this Mac's tailnet address. Never Funnel."""

    def __init__(self, run=_run, which=shutil.which, exists=os.path.exists):
        self.run, self.which, self.exists = run, which, exists

    def cli(self) -> str | None:
        return self.which("tailscale") or (TAILSCALE_APP if self.exists(TAILSCALE_APP) else None)

    def status(self) -> dict:
        """cli, state (Tailscale's BackendState, or NotRunning), magicdns, https, host (the Mac's name on the tailnet) and
        user (the Mac's Tailscale login). Never raises."""
        out = {"cli": self.cli(), "state": "", "magicdns": False, "https": False, "host": "", "user": ""}
        if not out["cli"]:
            return out
        try:
            d = json.loads(self.run([out["cli"], "status", "--json"], 15).stdout or "")
        except ValueError:
            d = None
        if not isinstance(d, dict):
            out["state"] = "NotRunning"
            return out
        me, tailnet = d.get("Self") or {}, d.get("CurrentTailnet") or {}
        certs = [c.rstrip(".") for c in d.get("CertDomains") or [] if isinstance(c, str) and c]
        dns = str(me.get("DNSName") or "").rstrip(".")
        user = (d.get("User") or {}).get(str(me.get("UserID")))
        out.update(state=str(d.get("BackendState") or ""), magicdns=bool(tailnet.get("MagicDNSEnabled")), https=bool(certs),
                   host=(dns if dns in certs else certs[0]) if certs else dns,
                   user=str(user.get("LoginName") or "") if isinstance(user, dict) else "")
        return out

    def config(self) -> dict | None:
        """`tailscale serve status --json`, or None if it couldn't be read."""
        cli = self.cli()
        if not cli:
            return None
        try:
            d = json.loads(self.run([cli, "serve", "status", "--json"], 15).stdout or "")
        except ValueError:
            return None
        return d if isinstance(d, dict) else None

    @staticmethod
    def proxy(cfg: dict, host: str) -> list[str]:
        """What https://host/ is set up to serve: the proxy target of each handler (other kinds show as their name)."""
        handlers = (((cfg.get("Web") or {}).get(f"{host}:443") or {}).get("Handlers") or {})
        return [str(h.get("Proxy") or "|".join(sorted(h))) if isinstance(h, dict) else "?" for h in handlers.values()]

    def ours(self, cfg: dict, host: str, port) -> bool:
        return self.proxy(cfg, host) == [f"http://{HOST}:{port}"] and not ((cfg.get("AllowFunnel") or {}).get(f"{host}:443"))

    def conflict(self, host: str, port) -> str:
        """Why the Mac's address can't be used for the phone (Funnel is on, or it already serves something else), or ''."""
        cfg = self.config()
        if not cfg:
            return ""
        if (cfg.get("AllowFunnel") or {}).get(f"{host}:443"):
            return ("Tailscale Funnel is on for this Mac's address, which makes it public. PC Deal Hunter won't use it. "
                    "Turn Funnel off in Terminal with: tailscale funnel --https=443 off")
        tcp = (cfg.get("TCP") or {}).get("443") or {}
        targets = self.proxy(cfg, host)
        if tcp.get("TCPForward") or (targets and not self.ours(cfg, host, port)):
            return (f"Tailscale already serves something else at https://{host}. If you don't need it anymore, run this in "
                    "Terminal, then try again: tailscale serve --https=443 off")
        return ""

    def serve_on(self, port: int) -> str:
        cli = self.cli()
        if not cli:
            return "Tailscale isn't installed."
        r = self.run([cli, "serve", "--bg", "--https=443", f"http://{HOST}:{port}"], 30)
        return f"Tailscale didn't set up the address ({last_line(r)})." if r.returncode else ""

    def serve_off(self) -> str:
        cli = self.cli()
        if not cli:
            return "Tailscale isn't installed."
        r = self.run([cli, "serve", "--https=443", "off"], 30)
        return f"Tailscale didn't remove the address ({last_line(r)})." if r.returncode else ""


# ---------------------------------------------------------------- the LaunchAgent

class ServeAgent(Agent):
    label = LABEL
    what = "the phone server"

    def problem(self, exe: str, frozen: bool) -> str:
        return copy_problem(exe, frozen, self.run, "Phone access needs")


# ---------------------------------------------------------------- pairing

class PhoneStore:
    """phone.json in the data folder (private): the server's port, the Mac's tailnet name and Tailscale user, whether the address
    is published, a pending pairing code (its hash only) and the paired phones (their tokens' hashes only).
    The window and the server both change it, under a file lock."""
    _mutex = threading.Lock()

    def __init__(self, path: Path, clock=now_utc):
        self.path, self.clock = path, clock
        self.lockfile = path.with_name(path.name + ".lock")

    def load(self) -> dict:
        try:
            d = json.loads(self.path.read_text())
        except (OSError, ValueError):
            d = None
        d = d if isinstance(d, dict) else {}
        d["phones"] = [p for p in d.get("phones") or [] if isinstance(p, dict) and isinstance(p.get("hash"), str) and p.get("id")]
        if not isinstance(d.get("code"), dict) or not isinstance(d["code"].get("hash"), str):
            d["code"] = None
        if not isinstance(d.get("port"), int):
            d["port"] = None
        return d

    @contextmanager
    def change(self):
        """Read, change and save phone.json, with no one else changing it in between."""
        with PhoneStore._mutex:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.lockfile, "a") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                try:
                    d = self.load()
                    yield d
                    write_private(self.path, json.dumps(d))
                finally:
                    fcntl.flock(fh, fcntl.LOCK_UN)

    def setup(self, **kw):
        with self.change() as d:
            d.update(kw)

    def forget(self):
        """Phone access is off: no port, no address, no paired phones, no code."""
        for p in (self.path, self.lockfile):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    def _expired(self, code: dict) -> bool:
        try:
            return self.clock() >= datetime.fromisoformat(code["expires"])
        except (KeyError, TypeError, ValueError):
            return True

    def new_code(self) -> tuple[str, str]:
        """A one-time code, good for CODE_MINUTES. Replaces any earlier one. Returns (code, expires)."""
        code = "".join(secrets.choice(ALPHABET) for _ in range(8))
        expires = iso(self.clock() + timedelta(minutes=CODE_MINUTES))
        with self.change() as d:
            d["code"] = {"hash": _hash(code), "expires": expires, "tries": 0}
        return code, expires

    def code_pending(self) -> str:
        """When the code waiting to be used expires, or '' if there's none."""
        c = self.load()["code"]
        return c["expires"] if c and not self._expired(c) else ""

    def pair(self, code, name: str) -> tuple[str, str]:
        """Use a pairing code. Returns (token, '') or ('', why not)."""
        given = tidy_code(code)
        with self.change() as d:
            c = d["code"]
            if not c:
                return "", "There's no pairing code waiting. On your Mac, open Settings > iPhone and click Pair a phone."
            if self._expired(c):
                d["code"] = None
                return "", "That code has expired. Make a new one on your Mac: Settings > iPhone > Pair a phone."
            if not given or not hmac.compare_digest(_hash(given), c["hash"]):
                c["tries"] = int(c.get("tries") or 0) + 1
                if c["tries"] >= CODE_TRIES:
                    d["code"] = None
                    return "", "That code was wrong too many times, so it was cancelled. Make a new one on your Mac."
                return "", "That code isn't right. Check it on your Mac and try again."
            if len(d["phones"]) >= MAX_PHONES:
                return "", f"{MAX_PHONES} phones are already paired. Remove one on your Mac first (Settings > iPhone)."
            token, now = secrets.token_urlsafe(32), iso(self.clock())
            d["code"] = None
            d["phones"].append({"id": "p" + secrets.token_hex(5), "name": str(name or "Phone")[:40], "hash": _hash(token),
                                "paired": now, "seen": now})
            return token, ""

    def phone_for(self, token: str) -> dict | None:
        """The paired phone this token belongs to, or None."""
        if not token or len(token) > 200:
            return None
        h = _hash(token)
        found = None
        for p in self.load()["phones"]:
            if hmac.compare_digest(p["hash"], h):
                found = p
        return found

    def seen(self, pid: str):
        """Note that a phone was just used (at most every SEEN_EVERY seconds). Fails quietly."""
        try:
            p = next((x for x in self.load()["phones"] if x["id"] == pid), None)
            last = datetime.fromisoformat(p["seen"]) if p and p.get("seen") else None
            if p and (not last or (self.clock() - last).total_seconds() >= SEEN_EVERY):
                with self.change() as d:
                    for x in d["phones"]:
                        if x["id"] == pid:
                            x["seen"] = iso(self.clock())
        except (OSError, ValueError, TypeError):
            pass

    def remove(self, pid) -> bool:
        with self.change() as d:
            n = len(d["phones"])
            d["phones"] = [p for p in d["phones"] if p["id"] != pid]
            return len(d["phones"]) < n

    def phones(self) -> list[dict]:
        """The paired phones, for Settings (never their hashes or push addresses)."""
        return [dict({k: p.get(k, "") for k in ("id", "name", "paired", "seen")}, push=isinstance(p.get("push"), dict))
                for p in self.load()["phones"]]

    # ------------------------------------------------------------ notifications on the phone (Web Push)
    def set_push(self, pid: str, sub: dict) -> bool:
        """This phone turned notifications on: where Apple's push service reaches it (already checked by notify.push_ok)."""
        with self.change() as d:
            for x in d["phones"]:
                if x["id"] == pid:
                    x["push"], x["unseen"] = sub, 0
                    return True
        return False

    def drop_push(self, pid: str) -> None:
        """Notifications off for this phone (it said so, or Apple's push service says the subscription is gone)."""
        with self.change() as d:
            for x in d["phones"]:
                if x["id"] == pid:
                    x.pop("push", None)
                    x.pop("unseen", None)

    def add_unseen(self, n: int) -> None:
        """n new alerts: each phone with notifications on counts them for its Home Screen badge."""
        if n > 0:
            with self.change() as d:
                for x in d["phones"]:
                    if isinstance(x.get("push"), dict):
                        x["unseen"] = int(x.get("unseen") or 0) + n

    def clear_unseen(self, pid: str) -> None:
        """The phone opened its Watchlist."""
        p = next((x for x in self.load()["phones"] if x["id"] == pid), None)
        if p and p.get("unseen"):
            with self.change() as d:
                for x in d["phones"]:
                    if x["id"] == pid:
                        x["unseen"] = 0


# ---------------------------------------------------------------- turning it on and off

class Phone:
    """Settings > iPhone, all together: the checklist, turning phone access on and off, pairing codes."""

    def __init__(self, data: Path, home: Path | None = None, uid: int | None = None, run=_run, which=shutil.which,
                 exists=os.path.exists, check=ping, sleep=time.sleep, clock=now_utc, start_wait: float = 15):
        self.store = PhoneStore(data / "phone.json", clock)
        self.agent = ServeAgent(home, uid, run)
        self.ts = Tailscale(run, which, exists)
        self.ping, self.sleep, self.start_wait = check, sleep, start_wait

    def status(self, exe: str, frozen: bool) -> dict:
        d, on = self.store.load(), self.agent.is_on()
        copy = self.agent.problem(exe, frozen)
        steps = [{"key": "app", "ok": not copy, "text": "This is the installed app", "fix": copy, "link": ""}] + checklist(self.ts.status())
        health = self.ping(d["port"]) if on and d["port"] else None
        return {"on": on, "address": f"https://{d['host']}" if on and d.get("host") else "", "ready": all(s["ok"] for s in steps),
                "steps": steps, "server": bool(health), "awake_now": bool(health and health.get("awake")),
                "phones": self.store.phones(), "code": self.store.code_pending()}

    def turn_on(self, exe: str, frozen: bool) -> str:
        """Start the server and publish it on the tailnet. Returns what went wrong, or ''. Half on is worse than off, so a
        failure undoes every step."""
        why = self.agent.problem(exe, frozen)
        if why:
            return why
        if self.agent.is_on() and self.ping(self.store.load()["port"]):
            return ""                             # already on
        st = self.ts.status()
        todo = [s for s in checklist(st) if not s["ok"]]
        if todo:
            return "Phone access can't be turned on yet. " + (todo[0]["fix"] or todo[0]["text"] + ".")
        old = self.store.load()["port"]
        port = old if port_free(old) else free_port()
        why = self.ts.conflict(st["host"], port)
        if why:
            return why
        self.store.forget()                       # a fresh start: no phones or codes from before
        self.store.setup(port=port, host=st["host"], user=st["user"], published=False)
        why = self.agent.load(job(exe))
        if why:
            self._undo()
            return why
        end = time.monotonic() + self.start_wait
        while not self.ping(self.store.load()["port"]):
            if time.monotonic() >= end:
                self._undo()
                return "The phone server didn't start, so phone access was left off. Try again, and if it happens again, restart the Mac."
            self.sleep(0.25)
        port = self.store.load()["port"]          # the server picks another port if that one was taken meanwhile
        why = self.ts.serve_on(port)
        if why:
            self._undo()
            return why + " Phone access was left off."
        self.store.setup(published=True)
        return ""

    def _undo(self):
        self.agent.turn_off()
        self.store.forget()

    def turn_off(self) -> str:
        """Remove everything phone access set up. Returns a warning, or ''."""
        d, warn = self.store.load(), ""
        if d.get("host") and d["port"]:
            cfg = self.ts.config()
            if cfg is None and d.get("published"):
                warn = ("Phone access is off, but Tailscale didn't answer, so this Mac's Tailscale address may still be set up. "
                        "When Tailscale is running, run this in Terminal: tailscale serve --https=443 off")
            elif cfg and self.ts.ours(cfg, d["host"], d["port"]):
                why = self.ts.serve_off()
                if why:
                    warn = f"Phone access is off, but {why[0].lower()}{why[1:]} Run this in Terminal: tailscale serve --https=443 off"
        why = self.agent.turn_off()
        self.store.forget()
        return why or warn

    def new_code(self) -> dict:
        d = self.store.load()
        if not self.agent.is_on() or not d.get("host"):
            return {"error": "Turn on phone access first."}
        code, expires = self.store.new_code()
        url = f"https://{d['host']}/pair#c={code}"
        return {"ok": True, "code": f"{code[:4]}-{code[4:]}", "url": url, "expires": expires, "qr": qr_path(url)}
