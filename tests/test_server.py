"""The phone's server (Phase 8a): only the listed methods can be called, every call needs a paired phone and the app's header,
other Tailscale users and other sites are refused, request limits, gzip, 127.0.0.1 only, and keep-awake. A real server on a free
port, with a fake Api behind it."""
import gzip
import http.client
import json
import threading
from pathlib import Path

import pytest

from dealhunter import phone as ph
from dealhunter import server as sv

ROOT = Path(__file__).parents[1]
HOST = "my-mac.tailnet-1234.example"


class FakeApi:
    """Every method the window has that matters here. Records what was called."""

    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def call(*a):
            self.calls.append((name, a))
            if name == "phone_state":
                return {"settings": {}, "inbox": False, "has_keys": True}
            if name == "boom":
                raise RuntimeError("secret detail")
            return {"ok": True, "method": name, "args": list(a)}
        return call


MAC_ONLY = ["save_keys", "test_keys", "quota", "save_inbox", "test_inbox", "remove_inbox", "open_link", "open_report", "export_build",
            "set_notifications", "test_notification", "notify_status", "set_auto_check", "auto_status", "phone_status",
            "set_phone_access", "phone_pair", "phone_pairing", "phone_remove", "open_fix", "opened_from_notification",
            "_run", "_state", "__init__", "boom"]


@pytest.fixture
def srv(tmp_path):
    store = ph.PhoneStore(tmp_path / "phone.json")
    store.setup(host=HOST, user="me@example.com", published=True)
    s = sv.Server(0, FakeApi(), store, tmp_path)
    threading.Thread(target=s.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    token, _ = store.pair(store.new_code()[0], "iPhone")
    s.token = token
    yield s
    s.shutdown()
    s.server_close()


def ask(s, method="POST", path="/api/get_state", body=None, headers=None, token=True, raw=None):
    c = http.client.HTTPConnection("127.0.0.1", s.port, timeout=5)
    h = {"Host": HOST, "X-DealHunter": "1", "Content-Type": "application/json"}
    if token:
        h["Cookie"] = f"{ph.COOKIE}={s.token if token is True else token}"
    h.update(headers or {})
    h = {k: v for k, v in h.items() if v is not None}
    data = raw if raw is not None else (json.dumps(body if body is not None else {"args": []}).encode() if method == "POST" else None)
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    out = r.read()
    if r.getheader("Content-Encoding") == "gzip":
        out = gzip.decompress(out)
    c.close()
    try:
        return r.status, json.loads(out), r
    except ValueError:
        return r.status, out, r


def test_it_only_listens_on_127_0_0_1(srv):
    assert srv.server_address[0] == "127.0.0.1"
    import inspect
    assert "host" not in inspect.signature(sv.Server).parameters                   # there's no way to ask for another address


def test_the_listed_methods_work(srv):
    assert set(sv.METHODS) == {"get_state", "start", "status", "cancel", "store_deals", "watchlist", "add_watch", "remove_watch",
                               "save_item", "unsave_item", "remove_ended", "recheck_saved", "clear_alerts", "export_text", "save_settings"}
    code, out, _ = ask(srv)
    assert code == 200 and out == {"settings": {}, "inbox": False, "has_keys": True} and srv.api.calls[-1] == ("phone_state", ())
    code, out, _ = ask(srv, path="/api/start", body={"args": ["parts", {"keyword": "RX 9070"}]})
    assert code == 200 and srv.api.calls[-1] == ("start", ("parts", {"keyword": "RX 9070"}))
    code, out, _ = ask(srv, path="/api/export_text", body={"args": ["markdown", {"items": []}, "Best value"]})
    assert srv.api.calls[-1] == ("export_text", ("markdown", {"items": []}, "Best value", ""))


@pytest.mark.parametrize("name", MAC_ONLY)
def test_mac_only_methods_are_never_reachable(srv, name):
    code, out, _ = ask(srv, path=f"/api/{name}", body={"args": ["a", "b"]})
    assert code == 404 and srv.api.calls == []


def test_the_phone_changes_only_what_to_look_for(srv):
    code, out, _ = ask(srv, path="/api/save_settings", body={"args": [{"budget_usd": 2000, "zip": "10001"}]})
    assert code == 200 and srv.api.calls[-1] == ("save_settings", ({"budget_usd": 2000, "zip": "10001"},))
    for bad in ({"check_every": 2}, {"notify": True}, {"phone_awake": True}, {"budget_usd": 2000, "check_compare": True}):
        srv.api.calls.clear()
        code, out, _ = ask(srv, path="/api/save_settings", body={"args": [bad]})
        assert out["error"] == "That setting can only be changed on the Mac." and srv.api.calls == []


@pytest.mark.parametrize("headers,token,code", [
    ({}, False, 401),                                                               # no cookie
    ({}, "not-the-token", 401),                                                     # a wrong token
    ({"Cookie": f"{ph.COOKIE}=\"bad"}, False, 401),                                 # a cookie that can't be read
    ({"X-DealHunter": None}, True, 403),                                            # without the app's header
    ({"X-DealHunter": "0"}, True, 403),
    ({"Tailscale-User-Login": "someone@else.com"}, True, 403),                      # another Tailscale user
    ({"Tailscale-User-Login": "ME@example.com"}, True, 200),                       # the Mac's own user
    ({"Tailscale-Funnel-Request": "?1"}, True, 403),                                # never answers the public internet
    ({"Origin": "https://evil.example"}, True, 403),                                # another site
    ({"Origin": f"https://{HOST}"}, True, 200),
    ({"Sec-Fetch-Site": "cross-site"}, True, 403),
    ({"Sec-Fetch-Site": "same-origin"}, True, 200),
    ({"Host": "evil.example"}, True, 403),                                          # DNS rebinding
    ({"Content-Type": "text/plain"}, True, 415),                                    # a plain form from another page
])
def test_who_gets_an_answer(srv, headers, token, code):
    got, out, _ = ask(srv, headers=headers, token=token)
    assert got == code
    if code != 200:
        assert srv.api.calls == [] and "error" in out


def test_a_removed_phone_is_refused(srv):
    srv.store.remove(srv.store.phone_for(srv.token)["id"])
    assert ask(srv)[0] == 401


def test_requests_must_be_small_and_well_formed(srv):
    assert ask(srv, raw=b'{"args": ["' + b"x" * (sv.MAX_BODY - 20) + b'"]}')[0] == 400    # just under 1 MB is read (and is junk here)
    assert ask(srv, raw=b"{not json")[0] == 400
    assert ask(srv, raw=b"[1, 2]")[0] == 400
    assert ask(srv, body={"args": "x"})[0] == 400
    assert ask(srv, path="/api/status", body={"args": [1, 2]})[0] == 400              # too many arguments for that method
    assert ask(srv, path="/api/start", body={"args": []})[0] == 400                   # too few
    assert srv.api.calls == []
    for length, code in ((None, 411), (str(sv.MAX_BODY + 1), 413), ("-5", 400), ("lots", 411)):
        c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)            # refused from the headers, before any body is read
        c.putrequest("POST", "/api/get_state", skip_host=True, skip_accept_encoding=True)
        for k, v in {"Host": HOST, "X-DealHunter": "1", "Content-Type": "application/json", "Cookie": f"{ph.COOKIE}={srv.token}",
                     "Content-Length": length}.items():
            if v is not None:
                c.putheader(k, v)
        c.endheaders()
        r = c.getresponse()
        assert r.status == code and r.getheader("Connection") == "close", length
        c.close()
    assert srv.api.calls == []


def test_slow_requests_time_out():
    assert sv.Handler.timeout == 10 and sv.TIMEOUT == 10


def test_errors_never_show_what_went_wrong_inside(srv, monkeypatch):
    monkeypatch.setitem(sv.METHODS, "boom", lambda api: api.boom())
    code, out, _ = ask(srv, path="/api/boom")
    assert code == 500 and out == {"error": "Something went wrong on the Mac."} and "secret" not in json.dumps(out)
    assert "boom failed: RuntimeError" in (srv.data / "server.log").read_text() and "secret" not in (srv.data / "server.log").read_text()


def test_answers_are_gzipped_and_never_cached(srv):
    code, out, r = ask(srv, path="/api/status", headers={"Accept-Encoding": "gzip"})
    assert code == 200 and r.getheader("Cache-Control") == "no-store" and r.getheader("X-Content-Type-Options") == "nosniff"
    code, page, r = ask(srv, method="GET", path="/", headers={"Accept-Encoding": "gzip"}, token=False)
    assert code == 200 and r.getheader("Content-Encoding") == "gzip" and b"PC Deal Hunter" in page
    assert "frame-ancestors 'none'" in r.getheader("Content-Security-Policy") and r.getheader("Content-Type").startswith("text/html")


def test_the_page_loads_without_pairing_but_holds_no_results(srv):
    build = sv.build_id()
    for path in ("/", "/pair"):
        code, page, _ = ask(srv, method="GET", path=path, token=False)
        assert code == 200 and page == (ROOT / "app" / "mobile.html").read_bytes().replace(b"{{BUILD}}", build.encode())
    code, sw, r = ask(srv, method="GET", path="/sw.js", token=False)
    assert code == 200 and b"{{BUILD}}" not in sw and build.encode() in sw and r.getheader("Content-Type").startswith("text/javascript")
    code, man, r = ask(srv, method="GET", path="/manifest.webmanifest", token=False)
    assert code == 200 and man["display"] == "standalone" and r.getheader("Content-Type") == "application/manifest+json"
    for path in ("/api", "/../config.yaml", "/app/main.py", "/mobile.html/../ui.html", "/mobile/sw.js", "/ui.html", "/icons/../main.py"):
        assert ask(srv, method="GET", path=path, token=False)[0] == 404
    assert ask(srv, method="GET", path="/", token=False, headers={"Tailscale-User-Login": "someone@else.com"})[0] == 403


def test_every_icon_and_launch_screen_has_a_route():
    assert {"/icons/icon-180.png", "/icons/icon-192.png", "/icons/icon-512.png", "/apple-touch-icon.png"} <= set(sv.STATIC)
    assert {f"/launch/{w}x{h}.png" for w, h, *_ in sv.LAUNCH} <= set(sv.STATIC)
    assert all(t == "image/png" for p, (f, t) in sv.STATIC.items() if p.endswith(".png"))


def test_drawn_files_come_from_the_build_folder_when_run_from_source(tmp_path, monkeypatch):
    app, build = tmp_path / "app", tmp_path / "build"
    (build / "mobile").mkdir(parents=True)
    (build / "mobile" / "icon-180.png").write_bytes(b"png")
    (app / "mobile").mkdir(parents=True)
    monkeypatch.setattr(sv, "WEB_DIRS", (app, build))
    assert sv.web_file("mobile/icon-180.png") == b"png" and sv.web_file("mobile/icon-512.png") is None
    (app / "mobile" / "icon-180.png").write_bytes(b"bundled")
    assert sv.web_file("mobile/icon-180.png") == b"bundled"                         # the app's own copy comes first


def test_the_build_changes_with_the_version_and_the_files(tmp_path, monkeypatch):
    import re
    for name in sv.SHELL:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes((ROOT / "app" / name).read_bytes())
    monkeypatch.setattr(sv, "WEB_DIRS", (tmp_path,))
    first = sv.build_id()
    assert re.fullmatch(r"\d+\.\d+\.\d+\+[0-9a-f]{10}", first) and first.split("+")[0] == (ROOT / "VERSION").read_text().strip()
    assert sv.build_id() == first                                                    # the same files, the same build
    (tmp_path / "mobile" / "sw.js").write_text("// changed")
    assert sv.build_id() != first
    monkeypatch.setattr(sv, "app_version", lambda: "9.9.9")
    assert sv.build_id().startswith("9.9.9+")


def test_pairing_sets_a_private_cookie(srv):
    code = srv.store.new_code()[0]
    got, out, r = ask(srv, path="/api/pair", body={"code": "WRONG123"}, token=False)
    assert got == 403 and "isn't right" in out["error"] and r.getheader("Set-Cookie") is None
    got, out, r = ask(srv, path="/api/pair", body={"code": code}, token=False, headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1)"})
    cookie = r.getheader("Set-Cookie")
    assert got == 200 and out == {"ok": True}
    assert cookie.startswith(ph.COOKIE + "=") and all(a in cookie for a in ("; Secure", "; HttpOnly", "; SameSite=Strict", "; Path=/"))
    token = cookie.split(";")[0].split("=", 1)[1]
    assert ask(srv, token=token)[0] == 200 and token not in (srv.data / "phone.json").read_text()
    assert srv.store.phone_for(token)["name"] == "iPhone"
    assert ask(srv, path="/api/pair", body={"code": code}, token=False, headers={"X-DealHunter": None})[0] == 403   # needs the header too


@pytest.mark.parametrize("app,name", [("home", "iPhone (Home Screen)"), ("safari", "iPhone (Safari)"), ("<b>x</b>", "iPhone"), (None, "iPhone")])
def test_phones_are_named_for_where_they_were_paired(srv, app, name):
    got, out, r = ask(srv, path="/api/pair", body={"code": srv.store.new_code()[0], "app": app}, token=False,
                      headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 26_1)"})
    token = r.getheader("Set-Cookie").split(";")[0].split("=", 1)[1]
    assert got == 200 and srv.store.phone_for(token)["name"] == name


def test_health_check_for_the_mac(srv):
    assert ph.ping(srv.port) == {"ok": True, "awake": False, "build": sv.build_id()}
    assert ph.ping(1) is None


def test_keep_awake_follows_the_setting():
    started = []

    class Proc:
        def __init__(self, cmd, **kw):
            self.cmd, self.alive = cmd, True
            started.append(self)

        def poll(self):
            return None if self.alive else 0

        def terminate(self):
            self.alive = False

        def wait(self, t):
            return 0
    want = [False]
    a = sv.Awake(lambda: want[0], popen=Proc, pid=4321)
    a.tick()
    assert not started and not a.on()
    want[0] = True
    a.tick()
    a.tick()
    assert len(started) == 1 and started[0].cmd == ["caffeinate", "-i", "-s", "-w", "4321"] and a.on()
    want[0] = False
    a.tick()
    assert not a.on() and not started[0].alive
    a = sv.Awake(lambda: 1 / 0, popen=Proc)                                         # a damaged setting means off
    a.tick()
    assert not a.on() and len(started) == 1


def test_serve_uses_the_saved_port_or_moves_and_republishes(tmp_path):
    import socket
    taken = socket.socket()
    taken.bind(("127.0.0.1", 0))
    taken.listen()
    store = ph.PhoneStore(tmp_path / "phone.json")
    store.setup(port=taken.getsockname()[1], host=HOST, user="me@example.com", published=True)
    published = []

    class TS:
        def serve_on(self, port):
            published.append(port)
            return ""
    got = {}

    def ready(s):
        got["port"] = s.port
        threading.Thread(target=s.shutdown, daemon=True).start()
    old = taken.getsockname()[1]
    assert sv.run(FakeApi(), tmp_path, tailscale=TS(), ready=ready) == 0
    taken.close()
    assert got["port"] != old and store.load()["port"] == got["port"] and published == [got["port"]]
    assert "started on 127.0.0.1:" in (tmp_path / "server.log").read_text()


def test_each_phone_changes_only_its_own_notifications(srv):
    """Phase 8c: the push methods act for the phone whose cookie made the request, never one named in it."""
    assert set(sv.WITH_PHONE) == {"push_status", "push_on", "push_off", "push_test", "alerts_seen"} and not set(sv.WITH_PHONE) & set(sv.METHODS)
    me = srv.store.phone_for(srv.token)["id"]
    sub = {"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}
    code, out, _ = ask(srv, path="/api/push_on", body={"args": [sub]})
    assert code == 200 and srv.api.calls[-1] == ("push_on", (me, sub))
    ask(srv, path="/api/alerts_seen")
    assert srv.api.calls[-1] == ("alerts_seen", (me,))
    assert ask(srv, path="/api/push_off", body={"args": ["p-someone-else"]})[0] == 400       # there's no way to name another phone
    assert ask(srv, path="/api/push_status", token=False)[0] == 401


def test_the_phone_may_change_the_shared_alert_choices(srv):
    code, out, _ = ask(srv, path="/api/save_settings", body={"args": [{"notify_watch": False, "quiet_hours": True}]})
    assert code == 200 and srv.api.calls[-1] == ("save_settings", ({"notify_watch": False, "quiet_hours": True},))
    for bad in ({"push": False}, {"notify": True}):                                       # the Mac's own switches stay on the Mac
        assert ask(srv, path="/api/save_settings", body={"args": [bad]})[1]["error"] == "That setting can only be changed on the Mac."
