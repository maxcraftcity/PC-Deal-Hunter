"""Settings > iPhone (Phase 8a): the Tailscale checklist and commands, the --serve LaunchAgent, pairing codes and tokens, the QR code,
and turning phone access on and off, with a fake Tailscale and a fake launchctl."""
import json
import plistlib
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

import install_app
from dealhunter import phone as ph
from dealhunter.phone import Phone, PhoneStore, Tailscale

EXE = "/Applications/PC Deal Hunter.app/Contents/MacOS/PC Deal Hunter"
CLI = ph.TAILSCALE_APP
HOST = "my-mac.tailnet-1234.example"


def status_json(state="Running", magicdns=True, https=True, user="me@example.com"):
    return {"BackendState": state, "Self": {"DNSName": HOST + ".", "UserID": 7, "HostName": "max-mbp"},
            "CurrentTailnet": {"Name": "example.com", "MagicDNSSuffix": "tailnet-1234.example", "MagicDNSEnabled": magicdns},
            "CertDomains": [HOST] if https else None, "User": {"7": {"ID": 7, "LoginName": user, "DisplayName": "Me"}}}


class Mac:
    """Fake tailscale, launchctl and xattr. Records every command."""

    def __init__(self, status=None, serve_config=None, serve_fails=False, bootstrap_fails=False, quarantined=False):
        self.status = status_json() if status is None else status
        self.config = {} if serve_config is None else serve_config
        self.serve_fails, self.bootstrap_fails, self.quarantined = serve_fails, bootstrap_fails, quarantined
        self.calls = []

    def __call__(self, cmd, timeout=30):
        self.calls.append(list(cmd))

        def done(rc=0, out="", err=""):
            return subprocess.CompletedProcess(cmd, rc, out, err)
        if cmd[0] == CLI and cmd[1:] == ["status", "--json"]:
            return done(out=json.dumps(self.status)) if self.status != "down" else \
                done(1, err="failed to connect to local Tailscale service; is Tailscale running?\n")
        if cmd[0] == CLI and cmd[1:] == ["serve", "status", "--json"]:
            return done(out=json.dumps(self.config)) if self.config != "down" else done(1, err="no connection\n")
        if cmd[0] == CLI and cmd[1] == "serve":
            if self.serve_fails:
                return done(1, err="error: serve config denied\n")
            if cmd[-1] == "off":
                self.config = {}
            else:
                self.config = {"TCP": {"443": {"HTTPS": True}}, "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": cmd[-1]}}}}}
            return done()
        if cmd[0] == "xattr":
            return done(0 if self.quarantined else 1)
        if cmd[:2] == ["launchctl", "bootstrap"] and self.bootstrap_fails:
            return done(5, err="Bootstrap failed: 5: Input/output error\n")
        return done()

    def ts(self):
        return [c for c in self.calls if c[0] == CLI]


def tailscale(mac, on_path=False, installed=True):
    return Tailscale(run=mac, which=lambda n: "/opt/homebrew/bin/tailscale" if on_path else None, exists=lambda p: installed)


# ---------------------------------------------------------------- finding Tailscale and the checklist

def test_finding_the_tailscale_command():
    assert Tailscale(which=lambda n: "/opt/homebrew/bin/tailscale", exists=lambda p: True).cli() == "/opt/homebrew/bin/tailscale"
    assert Tailscale(which=lambda n: None, exists=lambda p: p == CLI).cli() == CLI
    assert Tailscale(which=lambda n: None, exists=lambda p: False).cli() is None


def test_status_reads_what_phone_access_needs():
    st = tailscale(Mac()).status()
    assert st == {"cli": CLI, "state": "Running", "magicdns": True, "https": True, "host": HOST, "user": "me@example.com"}
    st = tailscale(Mac(status=status_json(https=False))).status()
    assert st["https"] is False and st["host"] == HOST
    assert tailscale(Mac(status="down")).status()["state"] == "NotRunning"
    assert tailscale(Mac(), installed=False).status() == {"cli": None, "state": "", "magicdns": False, "https": False, "host": "", "user": ""}


def steps(mac, installed=True):
    return {s["key"]: s for s in ph.checklist(tailscale(mac, installed=installed).status())}


def test_checklist_gives_a_plain_fix_for_each_problem():
    ok = steps(Mac())
    assert [s["ok"] for s in ok.values()] == [True, True, True, True] and all(not s["fix"] for s in ok.values())
    s = steps(Mac(), installed=False)
    assert s["installed"]["ok"] is False and "tailscale.com/download" in s["installed"]["fix"] and s["installed"]["link"] == "download"
    assert s["signed_in"]["ok"] is None and s["magicdns"]["ok"] is None             # can't be checked until Tailscale is there
    assert "Applications" in steps(Mac(status="down"))["signed_in"]["fix"]
    assert "sign in" in steps(Mac(status=status_json("NeedsLogin")))["signed_in"]["fix"]
    assert "Connect" in steps(Mac(status=status_json("Stopped")))["signed_in"]["fix"]
    s = steps(Mac(status=status_json(magicdns=False, https=False)))
    assert s["magicdns"]["ok"] is False and "Enable MagicDNS" in s["magicdns"]["fix"] and s["magicdns"]["link"] == "dns"
    assert s["https"]["ok"] is False and "HTTPS Certificates" in s["https"]["fix"] and "Enable HTTPS" in s["https"]["fix"]
    assert ph.FIXES["dns"] == "https://login.tailscale.com/admin/dns"


# ---------------------------------------------------------------- tailscale serve, never funnel

def test_serve_commands():
    mac = Mac()
    ts = tailscale(mac)
    assert ts.serve_on(51234) == "" and ts.serve_off() == ""
    assert mac.ts() == [[CLI, "serve", "--bg", "--https=443", "http://127.0.0.1:51234"], [CLI, "serve", "--https=443", "off"]]
    assert "denied" in tailscale(Mac(serve_fails=True)).serve_on(1)
    assert tailscale(Mac(), installed=False).serve_on(1) == "Tailscale isn't installed."


def test_never_funnel_and_never_another_address():
    import ast
    for f in (ph.__file__, ph.__file__.replace("phone.py", "server.py")):
        tree = ast.parse(open(f).read())
        docs = {id(n.body[0].value) for n in ast.walk(tree) if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef))
                and n.body and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
        values = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]
        assert not [v for v in values if "0.0.0.0" in v or v in ("::", "funnel")], f    # the docs may say "never"; the code never does
    assert ph.HOST == "127.0.0.1"


@pytest.mark.parametrize("config,ok", [
    ({}, True),
    ({"Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:51234"}}}}}, True),                 # ours from before
    ({"Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}, False),                 # something else
    ({"Web": {f"{HOST}:443": {"Handlers": {"/": {"Path": "/Library/WebServer/Documents"}}}}}, False),
    ({"TCP": {"443": {"TCPForward": "127.0.0.1:22"}}}, False),
    ({"AllowFunnel": {f"{HOST}:443": True}, "Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:51234"}}}}}, False),
    ({"Web": {"other-host.tailnet-1234.example:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}, True),
])
def test_an_address_already_in_use_is_left_alone(config, ok):
    why = tailscale(Mac(serve_config=config)).conflict(HOST, 51234)
    assert (why == "") == ok
    if "AllowFunnel" in config:
        assert "public" in why


# ---------------------------------------------------------------- the LaunchAgent

def test_the_server_job():
    assert ph.job(EXE) == {"Label": "local.pcdealhunter.serve", "ProgramArguments": [EXE, "--serve"], "RunAtLoad": True,
                           "KeepAlive": True, "ThrottleInterval": 10, "ProcessType": "Standard"}
    assert ph.PLIST == install_app.SERVE_PLIST                                      # the installer keeps it pointed at new copies


@pytest.mark.parametrize("exe,frozen,quarantined,ok", [
    (EXE, True, False, True),
    (EXE, False, False, False),
    ("/opt/pc-deal-hunter/build.noindex/PC Deal Hunter.app/Contents/MacOS/PC Deal Hunter", True, False, False),
    ("/private/var/folders/x/AppTranslocation/ABC/d/PC Deal Hunter.app/Contents/MacOS/PC Deal Hunter", True, False, False),
    (EXE, True, True, False),
])
def test_only_the_installed_app_can_turn_phone_access_on(tmp_path, exe, frozen, quarantined, ok):
    why = ph.ServeAgent(home=tmp_path, uid=501, run=Mac(quarantined=quarantined)).problem(exe, frozen)
    assert (why == "") == ok and (ok or why.endswith("Install the app first: ./build_app.sh --install"))


# ---------------------------------------------------------------- pairing codes and tokens

class Clock:
    def __init__(self):
        self.t = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)

    def __call__(self):
        return self.t


def test_a_code_pairs_one_phone_once(tmp_path):
    s = PhoneStore(tmp_path / "phone.json", Clock())
    code, _ = s.new_code()
    assert len(code) == 8 and set(code) <= set(ph.ALPHABET)
    token, why = s.pair(code[:4] + "-" + code[4:].lower(), "iPhone")              # typed with a dash, in lower case: fine
    assert token and why == "" and len(token) >= 40
    assert s.phone_for(token)["name"] == "iPhone" and s.phone_for(token + "x") is None and s.phone_for("") is None
    assert s.pair(code, "iPhone")[0] == "" and "no pairing code" in s.pair(code, "iPhone")[1]   # one time only
    assert s.code_pending() == ""


def test_only_hashes_are_kept(tmp_path):
    s = PhoneStore(tmp_path / "phone.json", Clock())
    code, _ = s.new_code()
    assert code not in (tmp_path / "phone.json").read_text()
    token, _ = s.pair(code, "iPhone")
    text = (tmp_path / "phone.json").read_text()
    assert token not in text and code not in text and ph._hash(token) in text
    assert (tmp_path / "phone.json").stat().st_mode & 0o777 == 0o600
    assert "hash" not in json.dumps(s.phones())


def test_codes_expire_after_10_minutes(tmp_path):
    clock = Clock()
    s = PhoneStore(tmp_path / "phone.json", clock)
    code, expires = s.new_code()
    assert datetime.fromisoformat(expires) == clock.t + timedelta(minutes=10) and s.code_pending() == expires
    clock.t += timedelta(minutes=9, seconds=59)
    assert s.code_pending()
    clock.t += timedelta(seconds=1)
    assert s.code_pending() == "" and "expired" in s.pair(code, "iPhone")[1]


def test_wrong_codes_cancel_it(tmp_path):
    s = PhoneStore(tmp_path / "phone.json", Clock())
    code, _ = s.new_code()
    for _ in range(ph.CODE_TRIES - 1):
        assert "isn't right" in s.pair("WRONGONE", "iPhone")[1]
    assert "too many times" in s.pair("WRONGONE", "iPhone")[1]
    assert s.pair(code, "iPhone")[0] == ""                                         # even the right code is no good now
    s.new_code()
    assert "isn't right" in s.pair("", "iPhone")[1]


def test_removing_a_phone_and_the_limit(tmp_path):
    s = PhoneStore(tmp_path / "phone.json", Clock())
    tokens = []
    for _ in range(ph.MAX_PHONES):
        tokens.append(s.pair(s.new_code()[0], "iPhone")[0])
    assert "already paired" in s.pair(s.new_code()[0], "iPhone")[1]
    first = s.phone_for(tokens[0])["id"]
    assert s.remove(first) and s.phone_for(tokens[0]) is None and s.phone_for(tokens[1])
    assert not s.remove(first)


def test_last_used_is_written_now_and_then(tmp_path):
    clock = Clock()
    s = PhoneStore(tmp_path / "phone.json", clock)
    token, _ = s.pair(s.new_code()[0], "iPhone")
    p = s.phone_for(token)
    clock.t += timedelta(minutes=5)
    s.seen(p["id"])
    assert s.phone_for(token)["seen"] == p["seen"]
    clock.t += timedelta(minutes=6)
    s.seen(p["id"])
    assert s.phone_for(token)["seen"] == ph.iso(clock.t)


@pytest.mark.parametrize("junk", ["", "[]", "{", '{"phones": "x", "code": 5, "port": "80"}', '{"phones": [{"id": "p1"}]}'])
def test_a_damaged_file_means_nothing_paired(tmp_path, junk):
    (tmp_path / "phone.json").write_text(junk)
    s = PhoneStore(tmp_path / "phone.json", Clock())
    assert s.load()["phones"] == [] and s.load()["code"] is None and s.load()["port"] is None
    assert s.phone_for("anything") is None and "no pairing code" in s.pair("ABCDEFGH", "iPhone")[1]


def test_phone_names_come_from_the_kind_of_device():
    assert ph.phone_name("Mozilla/5.0 (iPhone; CPU iPhone OS 26_1 like Mac OS X)") == "iPhone"
    assert ph.phone_name("Mozilla/5.0 (iPad; CPU OS 26_1 like Mac OS X)") == "iPad"
    assert ph.phone_name("") == "Phone"


# ---------------------------------------------------------------- the QR code

def test_qr_code_is_one_path_of_its_dark_modules():
    import re
    import segno
    url = f"https://{HOST}/pair#c=ABCDEFGH"
    q = ph.qr_path(url)
    matrix = segno.make(url, error="m", micro=False).matrix
    assert q["size"] == len(matrix) + 8
    runs = [(int(x), int(y), int(w)) for x, y, w in re.findall(r"M(\d+) (\d+)h(\d+)v1h-\3z", q["d"])]
    assert "".join(f"M{x} {y}h{w}v1h-{w}z" for x, y, w in runs) == q["d"]                  # nothing else in the path
    assert sum(w for _, _, w in runs) == sum(1 for row in matrix for v in row if v)
    assert all(4 <= x and x + w <= q["size"] - 4 and 4 <= y < q["size"] - 4 for x, y, w in runs)


# ---------------------------------------------------------------- turning it on and off

class Fixture:
    def __init__(self, tmp_path, mac=None, server_up=True):
        self.mac, self.up = mac or Mac(), server_up
        self.pings = []
        self.phone = Phone(tmp_path / "data", home=tmp_path / "home", uid=501, run=self.mac, which=lambda n: None,
                           exists=lambda p: True, check=self.ping, sleep=lambda s: None, clock=Clock(), start_wait=0.05)

    def ping(self, port):
        self.pings.append(port)
        return {"ok": True, "awake": False} if self.up and self.phone.agent.is_on() else None


@pytest.fixture
def fx(tmp_path):
    return Fixture(tmp_path)


def test_turning_phone_access_on_and_off(fx, tmp_path):
    p = fx.phone
    assert p.turn_on(EXE, True) == ""
    d = p.store.load()
    assert d["host"] == HOST and d["user"] == "me@example.com" and d["published"] and isinstance(d["port"], int)
    assert plistlib.loads(p.agent.plist.read_bytes()) == ph.job(EXE)
    assert [c for c in fx.mac.calls if c[0] == "launchctl"] == [["launchctl", "bootout", "gui/501/local.pcdealhunter.serve"],
                                                                  ["launchctl", "bootstrap", "gui/501", str(p.agent.plist)]]
    assert [CLI, "serve", "--bg", "--https=443", f"http://127.0.0.1:{d['port']}"] in fx.mac.ts()
    st = p.status(EXE, True)
    assert st["on"] and st["server"] and st["address"] == f"https://{HOST}" and st["ready"]
    token, _ = p.store.pair(p.new_code()["code"], "iPhone")
    assert token and p.status(EXE, True)["phones"][0]["name"] == "iPhone"
    fx.mac.calls.clear()
    assert p.turn_off() == ""
    assert [CLI, "serve", "--https=443", "off"] in fx.mac.ts() and fx.mac.config == {}
    assert not p.agent.plist.exists() and not (tmp_path / "data" / "phone.json").exists()       # everything it set up is gone
    assert ["launchctl", "bootout", "gui/501/local.pcdealhunter.serve"] in fx.mac.calls
    assert not p.status(EXE, True)["on"] and p.store.phone_for(token) is None


def test_nothing_is_set_up_until_tailscale_is_ready(tmp_path):
    fx = Fixture(tmp_path, Mac(status=status_json(https=False)))
    why = fx.phone.turn_on(EXE, True)
    assert why.startswith("Phone access can't be turned on yet.") and "Enable HTTPS" in why
    assert not fx.phone.agent.is_on() and not fx.mac.ts()[1:] and not (tmp_path / "data" / "phone.json").exists()
    assert "Install the app first" in Fixture(tmp_path).phone.turn_on(EXE, False)


@pytest.mark.parametrize("trouble", ["bootstrap", "server", "serve", "conflict"])
def test_a_failure_leaves_it_all_off(tmp_path, trouble):
    mac = Mac(bootstrap_fails=trouble == "bootstrap", serve_fails=trouble == "serve",
              serve_config={"Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}} if trouble == "conflict" else None)
    fx = Fixture(tmp_path, mac, server_up=trouble != "server")
    why = fx.phone.turn_on(EXE, True)
    assert why and not fx.phone.agent.is_on() and not (tmp_path / "data" / "phone.json").exists()
    assert {"bootstrap": "didn't start the phone server", "server": "didn't start", "serve": "left off",
            "conflict": "already serves something else"}[trouble] in why
    if trouble == "conflict":
        assert mac.config["Web"][f"{HOST}:443"]["Handlers"]["/"]["Proxy"] == "http://127.0.0.1:3000"       # left as it was


def test_turning_off_leaves_other_tailscale_setups_alone(fx):
    fx.phone.turn_on(EXE, True)
    other = {"Web": {f"{HOST}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3000"}}}}}
    fx.mac.config = dict(other)
    assert fx.phone.turn_off() == "" and fx.mac.config == other and [CLI, "serve", "--https=443", "off"] not in fx.mac.ts()


def test_turning_off_while_tailscale_is_down_says_what_to_do(fx):
    fx.phone.turn_on(EXE, True)
    fx.mac.config = "down"
    why = fx.phone.turn_off()
    assert "tailscale serve --https=443 off" in why and not fx.phone.agent.is_on()


def test_pairing_codes_need_phone_access(fx):
    assert fx.phone.new_code() == {"error": "Turn on phone access first."}
    fx.phone.turn_on(EXE, True)
    r = fx.phone.new_code()
    assert r["url"] == f"https://{HOST}/pair#c={r['code'].replace('-', '')}" and r["qr"]["d"] and len(r["code"]) == 9
    assert fx.phone.status(EXE, True)["code"] == r["expires"]


def test_push_subscriptions_and_the_badge_count(tmp_path):
    """Phase 8c: each phone's push subscription and its count of unseen alerts. Settings sees only whether it's on."""
    s = PhoneStore(tmp_path / "phone.json", Clock())
    a, _ = s.pair(s.new_code()[0], "iPhone (Home Screen)")
    b, _ = s.pair(s.new_code()[0], "iPhone (Safari)")
    pa, pb = s.phone_for(a)["id"], s.phone_for(b)["id"]
    sub = {"endpoint": "https://web.push.apple.com/secret-path", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}
    assert s.set_push(pa, sub) and not s.set_push("p-nobody", sub)
    assert [x["push"] for x in s.phones()] == [True, False] and "secret-path" not in json.dumps(s.phones())
    s.add_unseen(3)
    s.add_unseen(2)
    assert s.phone_for(a)["unseen"] == 5 and "unseen" not in s.phone_for(b)                 # only phones with notifications on count
    s.clear_unseen(pa)
    assert s.phone_for(a)["unseen"] == 0
    s.drop_push(pa)
    assert "push" not in s.phone_for(a) and not any(x["push"] for x in s.phones())
    s.set_push(pa, sub)
    s.forget()                                                                              # phone access off: subscriptions go too
    assert s.phones() == []
