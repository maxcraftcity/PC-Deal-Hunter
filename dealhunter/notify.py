"""Pop-up notifications, all in one place.

Inside the installed app they are macOS's own notifications (UserNotifications), so they carry the app's name and icon and a
click opens the right tab. Anywhere else (the command line), or if those can't be used, `osascript display notification`.
PushNotifier sends the same alerts to the paired iPhones that turned notifications on (Web Push, through Apple's push service,
so they arrive even when the phone isn't on Tailscale; only the Mac has to be online).
Also the rules: which alerts pop up, at most MAX_POPUPS per check, and quiet hours. Never raises."""
from __future__ import annotations

import base64
import json
import re
import subprocess
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

BUNDLE_ID = "local.pcdealhunter"
APP_NAME = "PC Deal Hunter"
MAX_POPUPS = 3
QUIET_FROM, QUIET_TO = 23, 8             # 11 PM to 8 AM
ALLOW_HOW = "To allow them: System Settings > Notifications > PC Deal Hunter."
TEST = ("Notifications are working", "This is how PC Deal Hunter will tell you about price drops.")
# which setting covers each kind of alert
KIND_SETTING = {"watch": "notify_watch", "price_drop": "notify_saved", "ending": "notify_saved", "gone": "notify_saved", "build": "notify_build"}
TAB = {"build": "compare"}               # the tab a click opens (everything else: the Watchlist)
# Web Push to the iPhone
PUSH_KEY = "push_key.pem"                # the Mac's VAPID key, made once, private
PUSH_SUB = "mailto:pc-deal-hunter@example.com"   # the contact Apple requires in every push (a mailto: or https: URL). Never a personal address
PUSH_TTL = 12 * 3600                     # seconds Apple keeps an alert for a phone that's switched off
PUSH_HOSTS = ("push.apple.com", "fcm.googleapis.com", "push.services.mozilla.com", "notify.windows.com")   # where pushes may go
GONE = (404, 410)                        # Apple's push service saying a phone's subscription no longer exists

_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(\.[\w\-]+)+")


def tidy(s, n: int) -> str:
    """One line, no email addresses (a listing title could hold one), at most n characters."""
    s = re.sub(r"\s+", " ", _EMAIL.sub("[email]", str(s or ""))).strip()
    return s if len(s) <= n else s[:n - 1].rstrip() + "…"


class Notifier:
    """The interface. name says which kind was used."""
    name = "none"

    def permission(self) -> str:
        """'allowed', 'denied', 'not asked', or 'unknown' (osascript can't tell)."""
        return "unknown"

    def ask(self) -> str:
        return self.permission()

    def send(self, title: str, body: str, tab: str = "watch", open_: dict | None = None) -> bool:
        """open_: on the iPhone, the screen a tap opens (a watch, a saved listing). The Mac's own pop-ups only use tab."""
        return False


class OsaNotifier(Notifier):
    """`osascript display notification`. The text goes in as arguments, never into the script, so nothing in it can break out."""
    name = "osascript"

    def __init__(self, run=subprocess.run):
        self.run = run

    def send(self, title, body, tab="watch", open_=None) -> bool:
        script = ["-e", "on run argv", "-e", f'display notification (item 2 of argv) with title "{APP_NAME}" subtitle (item 1 of argv)', "-e", "end run"]
        try:
            r = self.run(["osascript", *script, tidy(title, 120), tidy(body, 240)], capture_output=True, text=True, timeout=15, check=False)
            return r.returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


class MacNotifier(Notifier):
    """macOS UserNotifications. Only usable inside the app bundle: anywhere else they would come from Python."""
    name = "macos"
    STATUS = {0: "not asked", 1: "denied", 2: "allowed", 3: "allowed", 4: "allowed"}

    def __init__(self):
        import UserNotifications as U
        self.U, self.center = U, U.UNUserNotificationCenter.currentNotificationCenter()

    def _wait(self, start, seconds: float):
        """Call start(done) and wait for done(...) to be called. Returns its arguments, or None after `seconds`."""
        got, ev = [], threading.Event()

        def done(*a):
            got.append(a)
            ev.set()
        start(done)
        return got[0] if ev.wait(seconds) else None

    def permission(self) -> str:
        r = self._wait(self.center.getNotificationSettingsWithCompletionHandler_, 5)
        return self.STATUS.get(int(r[0].authorizationStatus()), "unknown") if r else "unknown"

    def ask(self) -> str:
        """Shows macOS's own Allow / Don't Allow question the first time; afterwards it answers at once."""
        opts = self.U.UNAuthorizationOptionAlert | self.U.UNAuthorizationOptionSound
        self._wait(lambda done: self.center.requestAuthorizationWithOptions_completionHandler_(opts, done), 120)
        return self.permission()

    def send(self, title, body, tab="watch", open_=None) -> bool:
        c = self.U.UNMutableNotificationContent.alloc().init()
        c.setTitle_(tidy(title, 120))
        c.setBody_(tidy(body, 240))
        c.setUserInfo_({"tab": tab})
        c.setSound_(self.U.UNNotificationSound.defaultSound())
        req = self.U.UNNotificationRequest.requestWithIdentifier_content_trigger_(str(uuid.uuid4()), c, None)
        r = self._wait(lambda done: self.center.addNotificationRequest_withCompletionHandler_(req, done), 10)
        return bool(r) and r[0] is None


class FakeNotifier(Notifier):
    """For tests: remembers what it would have shown."""
    name = "fake"

    def __init__(self, permission="allowed", answer="allowed", works=True):
        self.sent, self.asked, self._perm, self._answer, self.works = [], 0, permission, answer, works

    def permission(self):
        return self._perm

    def ask(self):
        self.asked += 1
        if self._perm == "not asked":
            self._perm = self._answer
        return self._perm

    def send(self, title, body, tab="watch", open_=None):
        if self.works:
            self.sent.append((tidy(title, 120), tidy(body, 240), tab))
        return self.works


class Fallback(Notifier):
    """macOS notifications, falling back to osascript if they fail with an error. A 'Don't Allow' is respected: no fallback then."""

    def __init__(self, mac: Notifier, osa: Notifier):
        self.mac, self.osa = mac, osa

    @property
    def name(self):
        return self.mac.name

    def permission(self):
        try:
            return self.mac.permission()
        except Exception:  # noqa: BLE001
            return self.osa.permission()

    def ask(self):
        try:
            return self.mac.ask()
        except Exception:  # noqa: BLE001
            return self.osa.ask()

    def send(self, title, body, tab="watch", open_=None):
        try:
            if self.mac.send(title, body, tab):
                return True
            if self.mac.permission() in ("denied", "not asked"):
                return False
        except Exception:  # noqa: BLE001
            pass
        return self.osa.send(title, body, tab)


# ---------------------------------------------------------------- Web Push to the iPhone
def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def vapid_key(data: Path):
    """The Mac's VAPID key pair: (private key, public key as the phone needs it). Made once and kept in the data folder, readable
    only by this account. It never leaves the Mac; only the public half is given to the phone."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from dealhunter.ebay import write_private
    path = data / PUSH_KEY
    key = None
    try:
        key = serialization.load_pem_private_key(path.read_bytes(), None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != "secp256r1":
            key = None
    except (OSError, ValueError, TypeError):
        key = None
    if key is None:
        key = ec.generate_private_key(ec.SECP256R1())
        write_private(path, key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                              serialization.NoEncryption()).decode())
    pub = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return key, b64u(pub)


_B64U = re.compile(r"[A-Za-z0-9_\-]+={0,2}")


def push_ok(sub) -> dict | None:
    """A phone's push subscription, checked: https to a known push service, with keys of the right shape. Anything else is None,
    so a phone can never make the Mac send requests somewhere else."""
    if not isinstance(sub, dict) or not isinstance(sub.get("keys"), dict):
        return None
    end, keys = str(sub.get("endpoint") or ""), sub["keys"]
    p256, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
    try:
        u = urlsplit(end)
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if u.scheme != "https" or len(end) > 1000 or not any(host == h or host.endswith("." + h) for h in PUSH_HOSTS):
        return None
    if not (_B64U.fullmatch(p256) and 80 <= len(p256) <= 100 and _B64U.fullmatch(auth) and 16 <= len(auth) <= 30):
        return None
    return {"endpoint": end, "keys": {"p256dh": p256, "auth": auth}}


def webpush_send(sub: dict, data: str, key) -> int:
    """Send one push with pywebpush. Returns the push service's HTTP status, or 0 if it couldn't be reached."""
    try:
        from py_vapid import Vapid02
        from pywebpush import WebPushException, webpush
    except ImportError:
        return 0
    claims = {"sub": PUSH_SUB, "exp": int(time.time()) + 12 * 3600}       # Apple refuses an expiry more than a day ahead
    try:
        r = webpush(sub, data, vapid_private_key=Vapid02(private_key=key), vapid_claims=claims, ttl=PUSH_TTL, timeout=10,
                    headers={"Urgency": "high"})
        return int(getattr(r, "status_code", 0) or 0)
    except WebPushException as e:
        return int(getattr(e.response, "status_code", 0) or 0)
    except Exception:  # noqa: BLE001 - no network, a bad reply: just not sent
        return 0


def opener(a: dict) -> dict:
    """What a tap on this alert opens on the iPhone: the watch, the saved listing, or Best deals."""
    kind = a.get("kind")
    if kind == "watch" and a.get("watch"):
        return {"tab": "watch", "watch": a["watch"]}
    if kind in ("price_drop", "ending", "gone") and a.get("key"):
        return {"tab": "watch", "saved": str(a["key"]).rsplit(":", 1)[0]}
    return {"tab": TAB.get(kind, "watch")}


class PushNotifier(Notifier):
    """Web Push to every paired iPhone that turned notifications on. The text is encrypted for the phone, so Apple's push service
    can't read it. A phone Apple says is gone (404 or 410) is forgotten. badge: include each phone's count of unseen alerts."""
    name = "push"

    def __init__(self, store, data: Path, send=None):
        self.store, self.data, self._send = store, data, send or webpush_send
        self.sent_to = 0                              # phones the last send reached

    def targets(self) -> list[dict]:
        return [p for p in self.store.load()["phones"] if isinstance(p.get("push"), dict)]

    def permission(self) -> str:
        return "allowed" if self.targets() else "not asked"

    def send(self, title, body, tab="watch", open_=None, only: str | None = None, badge: bool = True) -> bool:
        phones = [p for p in self.targets() if only is None or p["id"] == only]
        self.sent_to = 0
        if not phones:
            return False
        key, _ = vapid_key(self.data)
        for p in phones:
            msg = {"title": tidy(title, 120), "body": tidy(body, 240), "tab": tab, "open": open_ or {"tab": tab}}
            if badge:
                msg["badge"] = int(p.get("unseen") or 0)
            status = self._send(p["push"], json.dumps(msg), key)
            if 200 <= status < 300:
                self.sent_to += 1
            elif status in GONE:
                self.store.drop_push(p["id"])
        return self.sent_to > 0


def in_app() -> bool:
    try:
        from Foundation import NSBundle
        return NSBundle.mainBundle().bundleIdentifier() == BUNDLE_ID
    except Exception:  # noqa: BLE001
        return False


def pick() -> Notifier:
    """The best way to notify from this process."""
    if in_app():
        try:
            return Fallback(MacNotifier(), OsaNotifier())
        except Exception:  # noqa: BLE001
            pass
    return OsaNotifier()


_listener = None


def listen_for_clicks(on_click) -> bool:
    """Inside the app: call on_click(tab) when a notification is clicked, and show notifications even while the app is in front
    (macOS hides them otherwise, so a test notification would never appear). Must be set before the app finishes starting."""
    global _listener
    if not in_app():
        return False
    try:
        import objc
        import UserNotifications as U
        from Foundation import NSObject

        if _listener is None:
            class ClickListener(NSObject, protocols=[objc.protocolNamed("UNUserNotificationCenterDelegate")]):
                def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, center, response, handler):
                    try:
                        info = response.notification().request().content().userInfo() or {}
                        self.on_click(str(info.get("tab") or "watch"))
                    finally:
                        handler()

                def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, center, notification, handler):
                    handler(U.UNNotificationPresentationOptionBanner | U.UNNotificationPresentationOptionList | U.UNNotificationPresentationOptionSound)
            _listener = ClickListener.alloc().init()
        _listener.on_click = on_click
        U.UNUserNotificationCenter.currentNotificationCenter().setDelegate_(_listener)
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- the rules
def quiet(now: datetime, on: bool) -> bool:
    return bool(on) and (now.hour >= QUIET_FROM or now.hour < QUIET_TO)


def wanted(alerts: list[dict], prefs: dict) -> list[dict]:
    """The alerts whose kind the settings ask to hear about (A watch reaches your price, ...)."""
    return [a for a in alerts if prefs.get(KIND_SETTING.get(a.get("kind"), ""), True)]


SWITCH = {"notify": ("pop-ups are off", "macOS didn't show them"), "push": ("iPhone alerts are off", "no iPhone got them")}


def deliver(alerts: list[dict], prefs: dict, notifier: Notifier, now: datetime | None = None, switch: str = "notify") -> dict:
    """Pop up the alerts the settings allow. At most MAX_POPUPS pop-ups per check: past that, the first two and one more
    that groups the rest. During quiet hours nothing pops up and the alerts wait in the Watchlist. switch is the setting that
    turns these on: "notify" (pop-ups on this Mac) or "push" (Also send alerts to my iPhone); the other rules are shared.
    Returns {"shown": pop-ups shown, "held": alerts waiting for quiet hours to end, "why": why nothing popped up, or ""}."""
    now = now or datetime.now()
    want = wanted(alerts, prefs)
    if not want:
        return {"shown": 0, "held": 0, "why": "nothing to tell"}
    if not prefs.get(switch):
        return {"shown": 0, "held": 0, "why": SWITCH[switch][0]}
    if quiet(now, prefs.get("quiet_hours")):
        return {"shown": 0, "held": len(want), "why": "quiet hours"}
    pops = [(a["title"], a.get("body", ""), TAB.get(a["kind"], "watch"), opener(a)) for a in want]
    if len(pops) > MAX_POPUPS:
        rest = pops[MAX_POPUPS - 1:]
        tab = "compare" if all(p[2] == "compare" for p in rest) else "watch"
        pops = pops[:MAX_POPUPS - 1] + [(f"{len(rest)} more alerts", "Open the Watchlist." if tab == "watch" else "Open Best deals.", tab, {"tab": tab})]
    shown = sum(1 for p in pops if notifier.send(*p))
    return {"shown": shown, "held": 0, "why": "" if shown else SWITCH[switch][1]}
