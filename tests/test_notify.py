"""Pop-up notifications (Phase 6): which alerts pop up, grouping, quiet hours, safe wording, and the fallbacks."""
import subprocess
from datetime import datetime

import pytest

from dealhunter import notify
from dealhunter.notify import Fallback, FakeNotifier, OsaNotifier, deliver

ON = {"notify": True, "notify_watch": True, "notify_saved": True, "notify_build": True, "quiet_hours": False}
NOON = datetime(2026, 11, 30, 12, 0)


def alert(kind="watch", n=1):
    return {"kind": kind, "title": f"Alert {n}", "body": f"Body {n}"}


def test_nothing_pops_up_when_off_or_not_wanted():
    n = FakeNotifier()
    assert deliver([alert()], dict(ON, notify=False), n, NOON) == {"shown": 0, "held": 0, "why": "pop-ups are off"}
    assert deliver([alert("watch")], dict(ON, notify_watch=False), n, NOON)["why"] == "nothing to tell"
    assert deliver([alert("price_drop"), alert("gone"), alert("ending")], dict(ON, notify_saved=False), n, NOON)["shown"] == 0
    assert deliver([], ON, n, NOON)["shown"] == 0 and n.sent == []


def test_up_to_three_pop_up_each_with_its_tab():
    n = FakeNotifier()
    r = deliver([alert("watch", 1), alert("price_drop", 2), alert("build", 3)], ON, n, NOON)
    assert r == {"shown": 3, "held": 0, "why": ""}
    assert n.sent == [("Alert 1", "Body 1", "watch"), ("Alert 2", "Body 2", "watch"), ("Alert 3", "Body 3", "compare")]


def test_the_rest_are_grouped_into_one():
    n = FakeNotifier()
    r = deliver([alert("watch", i) for i in range(6)], ON, n, NOON)
    assert r["shown"] == 3 and len(n.sent) == 3                                     # never more than 3 per check
    assert n.sent[:2] == [("Alert 0", "Body 0", "watch"), ("Alert 1", "Body 1", "watch")]
    assert n.sent[2] == ("4 more alerts", "Open the Watchlist.", "watch")
    n = FakeNotifier()
    deliver([alert("watch", 0), alert("watch", 1)] + [alert("build", i) for i in range(3)], ON, n, NOON)
    assert n.sent[2] == ("3 more alerts", "Open Best deals.", "compare")


@pytest.mark.parametrize("hour,minute,quiet", [(22, 59, False), (23, 0, True), (2, 30, True), (7, 59, True), (8, 0, False)])
def test_quiet_hours(hour, minute, quiet):
    n = FakeNotifier()
    r = deliver([alert(), alert()], dict(ON, quiet_hours=True), n, datetime(2026, 11, 30, hour, minute))
    assert (r == {"shown": 0, "held": 2, "why": "quiet hours"}) == quiet and bool(n.sent) != quiet
    assert deliver([alert()], ON, FakeNotifier(), datetime(2026, 11, 30, 2, 0))["shown"] == 1     # off by default


def test_failed_pop_ups_are_reported():
    assert deliver([alert()], ON, FakeNotifier(works=False), NOON) == {"shown": 0, "held": 0, "why": "macOS didn't show them"}


def test_wording_is_tidy_and_never_holds_an_email_address():
    assert notify.tidy("Contact  seller@example.com\nfor  deals", 100) == "Contact [email] for deals"
    assert notify.tidy("x" * 300, 120).endswith("…") and len(notify.tidy("x" * 300, 120)) == 120
    n = FakeNotifier()
    deliver([{"kind": "watch", "title": "RX 9070 XT hit your price", "body": "ask me@me.com $541"}], ON, n, NOON)
    assert "@" not in n.sent[0][1]


def test_osascript_gets_the_text_as_arguments_not_code():
    ran = []
    o = OsaNotifier(run=lambda cmd, **k: ran.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    assert o.send('Price "drop"', 'a " & do shell script "x', "watch")
    cmd = ran[0]
    assert cmd[0] == "osascript" and cmd[-2:] == ['Price "drop"', 'a " & do shell script "x']
    assert all('drop' not in part and 'shell' not in part for part in cmd[1:-2])       # the script itself never contains the text
    assert not OsaNotifier(run=lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "", "")).send("t", "b")
    def broken(cmd, **k):
        raise OSError("no osascript")
    assert not OsaNotifier(run=broken).send("t", "b")


class Boom(notify.Notifier):
    name = "macos"

    def send(self, *a):
        raise RuntimeError("UserNotifications failed")

    def permission(self):
        raise RuntimeError("no")


def test_falls_back_to_osascript_only_on_errors():
    osa = FakeNotifier()
    f = Fallback(Boom(), osa)
    assert f.send("t", "b") and osa.sent == [("t", "b", "watch")] and f.permission() == "allowed"
    for perm in ("denied", "not asked"):                                            # a "Don't Allow" is respected
        osa = FakeNotifier()
        assert not Fallback(FakeNotifier(permission=perm, works=False), osa).send("t", "b") and osa.sent == []
    osa, mac = FakeNotifier(), FakeNotifier()
    assert Fallback(mac, osa).send("t", "b") and mac.sent and not osa.sent


def test_outside_the_app_it_uses_osascript():
    assert not notify.in_app() and isinstance(notify.pick(), OsaNotifier)          # tests run as Python, not as the app
    assert notify.listen_for_clicks(lambda tab: None) is False


def test_the_fake_asks_once():
    n = FakeNotifier(permission="not asked", answer="denied")
    assert n.ask() == "denied" and n.ask() == "denied" and n.asked == 2 and n.permission() == "denied"


# ---------------------------------------------------------------- Phase 8c: Web Push to the iPhone
import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from dealhunter import notify as nt
from dealhunter.phone import PhoneStore

APPLE = "https://web.push.apple.com/QGuQyavXutnMH8qB0Y"


def phone_with_push(tmp_path, sub=None):
    store = PhoneStore(tmp_path / "phone.json")
    token, _ = store.pair(store.new_code()[0], "iPhone")
    pid = store.phone_for(token)["id"]
    store.set_push(pid, sub or {"endpoint": APPLE, "keys": {"p256dh": "B" * 87, "auth": "a" * 22}})
    return store, pid


def test_the_macs_key_is_made_once_and_kept_private(tmp_path):
    k1, pub1 = nt.vapid_key(tmp_path)
    k2, pub2 = nt.vapid_key(tmp_path)
    assert pub1 == pub2 and len(pub1) == 87 and base64.urlsafe_b64decode(pub1 + "=")[0] == 4      # an uncompressed P-256 point
    assert (tmp_path / nt.PUSH_KEY).stat().st_mode & 0o777 == 0o600 and pub1 not in (tmp_path / nt.PUSH_KEY).read_text()
    (tmp_path / nt.PUSH_KEY).write_text("damaged")
    assert nt.vapid_key(tmp_path)[1] != pub1                                                      # a damaged key is replaced


@pytest.mark.parametrize("sub,ok", [
    ({"endpoint": APPLE, "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}, True),
    ({"endpoint": "https://fcm.googleapis.com/fcm/send/x", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}, True),
    ({"endpoint": "https://evil.example/web.push.apple.com", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}, False),   # never somewhere else
    ({"endpoint": "https://push.apple.com.evil.example/x", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}, False),
    ({"endpoint": "http://web.push.apple.com/x", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}, False),
    ({"endpoint": APPLE, "keys": {"p256dh": "<script>", "auth": "a" * 22}}, False),
    ({"endpoint": APPLE, "keys": {"p256dh": "B" * 87}}, False), ({"endpoint": APPLE}, False), ("x", False), (None, False),
])
def test_only_real_push_subscriptions_are_kept(sub, ok):
    assert (nt.push_ok(sub) is not None) == ok


def test_push_sends_each_phone_its_alert_and_badge(tmp_path):
    store, pid = phone_with_push(tmp_path)
    store.add_unseen(4)
    sent = []
    n = nt.PushNotifier(store, tmp_path, send=lambda sub, data, key: sent.append((sub, json.loads(data))) or 201)
    assert n.permission() == "allowed"
    assert n.send("RX 9070 XT hit your price", "Seller me@example.com: $541", "watch", {"tab": "watch", "watch": "w1"})
    sub, msg = sent[0]
    assert sub["endpoint"] == APPLE and msg == {"title": "RX 9070 XT hit your price", "body": "Seller [email]: $541", "tab": "watch",
                                                "open": {"tab": "watch", "watch": "w1"}, "badge": 4}         # never an email address
    assert n.send("Test", "x", badge=False) and "badge" not in sent[-1][1] and n.sent_to == 1


@pytest.mark.parametrize("status,kept", [(404, False), (410, False), (403, True), (429, True), (500, True), (0, True)])
def test_a_phone_apple_says_is_gone_is_forgotten(tmp_path, status, kept):
    store, pid = phone_with_push(tmp_path)
    n = nt.PushNotifier(store, tmp_path, send=lambda *a: status)
    assert n.send("t", "b") is False and n.sent_to == 0
    assert bool(n.targets()) == kept and (store.phones()[0]["push"] is kept)


def test_iphone_alerts_follow_the_same_rules(tmp_path):
    store, pid = phone_with_push(tmp_path)
    sent = []
    n = nt.PushNotifier(store, tmp_path, send=lambda sub, data, key: sent.append(json.loads(data)) or 201)
    prefs = dict(ON, notify=False, push=True)                                           # the Mac's pop-ups off, the iPhone on
    r = nt.deliver([alert("watch", i) for i in range(5)], prefs, n, NOON, switch="push")
    assert r == {"shown": 3, "held": 0, "why": ""} and sent[2]["title"] == "3 more alerts"
    assert nt.deliver([alert()], dict(prefs, push=False), n, NOON, switch="push")["why"] == "iPhone alerts are off"
    assert nt.deliver([alert()], dict(prefs, quiet_hours=True), n, datetime(2026, 11, 30, 23, 30), switch="push")["held"] == 1
    assert nt.deliver([alert("build")], dict(prefs, notify_build=False), n, NOON, switch="push")["why"] == "nothing to tell"
    assert nt.opener({"kind": "price_drop", "key": "ebay:12:331.0"}) == {"tab": "watch", "saved": "ebay:12"}
    assert nt.opener({"kind": "build"}) == {"tab": "compare"} and nt.opener({"kind": "watch", "watch": "w9"}) == {"tab": "watch", "watch": "w9"}


def test_a_real_push_is_encrypted_for_the_phone_and_signed_the_way_apple_wants(tmp_path):
    """pywebpush end to end, against a stand-in push service: the phone's keys decrypt it, and the VAPID token has Apple's claims."""
    import http_ece
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    phone_key, auth = ec.generate_private_key(ec.SECP256R1()), b"0123456789abcdef"
    p256 = phone_key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    got = {}

    class Push(BaseHTTPRequestHandler):
        def do_POST(self):
            got["headers"] = dict(self.headers)
            got["body"] = self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(201)
            self.end_headers()

        def log_message(self, *a):
            pass
    srv = HTTPServer(("127.0.0.1", 0), Push)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    endpoint = f"http://127.0.0.1:{srv.server_address[1]}/push/abc"
    key, pub = nt.vapid_key(tmp_path)
    status = nt.webpush_send({"endpoint": endpoint, "keys": {"p256dh": nt.b64u(p256), "auth": nt.b64u(auth)}}, '{"title":"Hi"}', key)
    srv.server_close()
    assert status == 201
    assert http_ece.decrypt(got["body"], private_key=phone_key, auth_secret=auth, version="aes128gcm") == b'{"title":"Hi"}'
    h = {k.lower(): v for k, v in got["headers"].items()}
    assert h["ttl"] == str(nt.PUSH_TTL) and h["urgency"] == "high" and h["content-encoding"] == "aes128gcm"
    auth_h = h["authorization"]
    assert auth_h.startswith("vapid t=") and f"k={pub}" in auth_h
    jwt = auth_h.split("t=", 1)[1].split(",", 1)[0]
    head, claims, sig = jwt.split(".")
    pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    c = json.loads(pad(claims))
    assert c["sub"] == nt.PUSH_SUB and c["sub"].startswith("mailto:") and c["aud"] == f"http://127.0.0.1:{srv.server_address[1]}"
    import time as _t
    assert 0 < c["exp"] - _t.time() <= 24 * 3600                                       # Apple refuses more than a day ahead
    raw = pad(sig)
    key.public_key().verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                            f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))       # signed with the Mac's key


def test_a_push_service_that_cant_be_reached_is_just_not_sent(tmp_path):
    key, _ = nt.vapid_key(tmp_path)
    assert nt.webpush_send({"endpoint": "http://127.0.0.1:1/x", "keys": {"p256dh": nt.b64u(b"\x04" + b"\x01" * 64), "auth": "a" * 22}}, "{}", key) == 0
