"""The window's backend, without a window or a network."""
import importlib.util
import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest
from .test_ebay import Fake, R, item
from dealhunter.ebay import EbayClient, EbayDown


@pytest.fixture
def m(tmp_path, monkeypatch):
    monkeypatch.setenv("DEALHUNTER_DATA", str(tmp_path / "data"))
    spec = importlib.util.spec_from_file_location("appmain", Path(__file__).parents[1] / "app" / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DATA.mkdir()
    mod.fake = Fake([item(1, "MSI RTX 4070 12GB", 500)])
    real = EbayClient.__init__
    monkeypatch.setattr(EbayClient, "__init__", lambda self, cfg, root, session=None, **k: real(self, cfg, root, mod.fake, **k))
    monkeypatch.setattr(EbayClient, "_wait", lambda self, s: None)
    mod.leads = []                                # the deal sites, without the network
    monkeypatch.setattr(mod, "gather", lambda *a, **k: {"leads": mod.leads, "sources": [], "when": datetime.now(timezone.utc).isoformat()})
    return mod


def keys(m):
    (m.DATA / ".env").write_text("EBAY_CLIENT_ID=id-id-id-id\nEBAY_CLIENT_SECRET=secret-secret\n")


def wait(a, limit=20):
    t = time.time()
    while a.status()["state"] == "running" and time.time() - t < limit:
        time.sleep(0.02)
    return a.status()


@pytest.mark.parametrize("bad", [None, [], {"check_every": 5}, {"budget_usd": "nan"}, {"budget_usd": float("inf")}, {"budget_usd": -5}, {"ram_gb": 16.5}, {"ram_gb": 9999},
                                 {"zip": "00000"}, {"zip": "abc"}, {"gpu_nvidia": False, "gpu_amd": False}, {"storage_tb": ""}, {"min_gpu_vram_gb": "<b>"}])
def test_bad_settings_are_refused(m, bad):
    a = m.Api()
    s = {**m.DEFAULTS, **bad} if isinstance(bad, dict) and bad else bad
    assert "error" in a.save_settings(s) and m.settings() == m.DEFAULTS


def test_app_knows_its_version(m):
    v = (Path(__file__).parents[1] / "VERSION").read_text().strip()
    assert m.Api().get_state()["version"] == v and m.app_version() == v
    ui = (Path(__file__).parents[1] / "app" / "ui.html").read_text()
    assert 'id="appVersion"' in ui and "'PC Deal Hunter '+s.version" in ui


def test_settings_change_the_search(m):
    a = m.Api()
    assert a.save_settings({**m.DEFAULTS, "budget_usd": "2500", "ram_gb": 64, "min_gpu_vram_gb": 12, "storage_tb": 2, "include_tax": False, "zip": "10001"}) == {"ok": True}
    c = m.config()
    assert c["target"]["budget_usd"] == 2500 and c["requirements"]["ram_min_gb"] == 64 and c["location"]["zip"] == "10001" and not c["target"]["include_tax"]
    assert c["requirements"]["gpu_brands"] == ["nvidia", "amd"]
    assert a.save_settings({**m.DEFAULTS, "gpu_amd": False}) == {"ok": True}
    assert m.config()["requirements"]["gpu_brands"] == ["nvidia"] and m.Api().get_state()["settings"]["gpu_amd"] is False


@pytest.mark.parametrize("junk", ["", "[]", "null", "\"x\"", "{\"nope\":1}", "{\"budget_usd\":\"x\"}", "{"])
def test_corrupt_files_never_break_startup(m, junk):
    for f in ("settings.json", "last_compare.json"):
        (m.DATA / f).write_text(junk)
    (m.DATA / ".env").write_bytes(b"\xff\xfe junk")
    st = m.Api().get_state()
    assert st["settings"] == m.DEFAULTS and st["last"] is None and not st["has_keys"]


def test_wrong_keys_never_replace_working_ones(m):
    keys(m)
    before = (m.DATA / ".env").read_text()
    m.fake.post = lambda *a, **k: R({"error": "invalid_client"}, 401)
    assert "not saved" in m.Api().save_keys("wrong-wrong-id", "wrong-wrong-secret")["error"]
    m.fake.offline = True
    assert (m.DATA / ".env").read_text() == before


def test_no_keys(m):
    assert m.Api().start("compare")["error"] == m.NO_KEYS


def test_search_and_unknown_part(m):
    keys(m)
    a = m.Api()
    a.start("parts", {"keyword": "RTX 4070", "category": "gpu"})
    assert wait(a)["result"]["listings"][0]["total"] == 500
    a.start("parts", {"keyword": "zzz"})
    assert "kind of part" in wait(a)["error"]
    a.start("parts", {"keyword": "   "})
    assert "Type something" in wait(a)["error"]


def test_failed_compare_keeps_saved_results(m):
    keys(m)
    (m.DATA / "last_compare.json").write_text("GOOD")
    m.fake.offline = True
    a = m.Api()
    a.start("compare")
    assert "internet" in wait(a)["error"] and (m.DATA / "last_compare.json").read_text() == "GOOD"


def test_cancel_is_immediate_and_saves_nothing(m, monkeypatch):
    keys(m)
    get = m.fake.get
    m.fake.get = lambda *a, **k: (time.sleep(0.3), get(*a, **k))[1]
    a = m.Api()
    a.start("compare")
    time.sleep(0.1)
    a.cancel()
    assert a.status()["state"] == "cancelled"
    assert a.start("parts", {"keyword": "RTX 4070"}) == {"ok": True}      # can start again at once
    assert wait(a)["state"] == "done" and not (m.DATA / "last_compare.json").exists()


def test_only_one_search_at_a_time(m):
    keys(m)
    get = m.fake.get
    m.fake.get = lambda *a, **k: (time.sleep(0.1), get(*a, **k))[1]
    a = m.Api()
    assert [("ok" in a.start("parts", {"keyword": "RTX 4070"})) for _ in range(5)].count(True) == 1
    wait(a)


def test_links_only_open_ebay_and_known_shops(m, monkeypatch):
    opened = []
    monkeypatch.setattr(m.subprocess, "run", lambda c, **k: opened.append(c))
    a = m.Api()
    for u in ("http://www.ebay.com/x", "https://evil.com/ebay.com", "https://ebay.com.evil.com", "file:///etc/passwd", "javascript:alert(1)", None, "https://[bad",
              "https://bestbuy.com.evil.com/x", "http://www.bestbuy.com/x", "https://notdealnews.com/x"):
        assert not a.open_link(u)["ok"]
    assert a.open_link("https://www.ebay.com/itm/1")["ok"] and len(opened) == 1
    assert a.open_link("https://www.bestbuy.com/site/x")["ok"] and a.open_link("https://www.dealnews.com/x.html?iref=rss")["ok"] and len(opened) == 3


def test_damaged_history_is_replaced(m):
    p = m.DATA / "price_history.sqlite"
    p.write_text("junk")
    h = m.History(p)
    assert h.swap("t", "k", 5, "x") is None and h.swap("t", "k", 4, "x") == 5
    assert sqlite3.connect(p).execute("select count(*) from compare_totals").fetchone()[0] == 2


def test_report_before_any_run(m):
    assert "no report" in m.Api().open_report()["error"]


def test_selftest_saves_pictures(m, tmp_path, monkeypatch):
    """selftest() with a folder saves a picture of every tab, without a real window."""
    monkeypatch.setattr(time, "sleep", lambda s: None)
    shots, saved = tmp_path / "shots", []

    class Window:
        def evaluate_js(self, js):
            return True if js.startswith("(()=>") or js == "!dealsBusy" else ""

        def load_html(self, html):
            assert "window.__REPORT=" in html

        def destroy(self):
            pass

    class Api:
        def status(self):
            return {"state": "done"}

        def get_state(self):
            return {"settings": {}, "tax": 0.06, "last": {"picks": []}}

    def shoot(window, path):
        saved.append(Path(path).name)
        Path(path).write_bytes(b"png")
        return True
    m.selftest(Window(), Api(), str(tmp_path / "log.txt"), "RX 7800 XT", str(shots), shoot)
    assert saved == ["1-best-deals.png", "2-best-deals-choices.png", "3-best-deals-parts-list.png", "4-best-deals-near-misses.png",
                     "5-parts.png", "6-prebuilts.png", "7-searching.png", "8-store-deals.png", "9-settings.png", "10-report.png"]
    log = (tmp_path / "log.txt").read_text()
    assert "Traceback" not in log and log.count(": saved") == 10
    saved.clear()
    m.selftest(Window(), Api(), str(tmp_path / "log2.txt"), "RX 7800 XT", None, shoot)     # no folder: no pictures
    assert saved == []


def test_parts_search_saves_prices_and_shows_history(m):
    from datetime import date, timedelta
    from .conftest import mk
    keys(m)
    a, today = m.Api(), date.today()
    a.start("parts", {"keyword": "RTX 4070", "category": "gpu"})
    first = wait(a)["result"]["listings"][0]
    assert "history" not in first                                                  # the first day: nothing to show yet
    db = sqlite3.connect(m.DATA / "price_history.sqlite")
    assert db.execute("SELECT day, model_key, cond, low FROM model_prices").fetchall() == [(today.isoformat(), first["model_key"], "new", 500)]
    h = m.History(m.DATA / "price_history.sqlite")
    for n in range(1, 5):                                                           # four earlier days at $560
        h.record_prices([mk("gpu", "card", 560, model_key=first["model_key"])], (today - timedelta(days=n)).isoformat())
    a.start("parts", {"keyword": "RTX 4070", "category": "gpu"})
    hist = wait(a)["result"]["listings"][0]["history"]
    assert hist["badge"] == "30-day low" and hist["days"] == 5 and hist["series"][-1] == [today.isoformat(), 500]


def test_history_trouble_never_breaks_a_search(m, monkeypatch):
    keys(m)
    monkeypatch.setattr(m, "add_history", lambda *a: 1 / 0)
    (m.DATA / "price_history.sqlite").mkdir()                                       # can't even be opened
    a = m.Api()
    a.start("parts", {"keyword": "RTX 4070", "category": "gpu"})
    assert wait(a)["result"]["listings"][0]["total"] == 500


def test_build_rows_are_every_part_of_every_build(m):
    b = lambda *ids: {"items": [{"item_id": i} for i in ids]}
    out = {"picks": [{"build": b("1", "2")}, {"build": None, "listing": {"item_id": "pre"}}], "cheapest": b("3"), "over": None}
    assert [r["item_id"] for r in m.build_rows(out)] == ["1", "2", "3"]


def test_watchlist_through_the_app(m):
    keys(m)
    m.fake.left = 5000
    a = m.Api()
    assert a.watchlist()["watches"] == [] and a.start("watches") == {"ok": True} and "Add a watch first" in wait(a)["error"]
    assert "error" in a.add_watch({"keyword": "", "category": "gpu", "target": 500})
    assert a.add_watch({"keyword": "RTX 4070", "category": "gpu", "target": 505})["ok"]
    a.start("watches")
    r = wait(a)
    assert r["state"] == "done" and r["kind"] == "watches", r
    w = r["result"]["watches"][0]
    assert w["hit"] and w["best"]["total"] == 500 and "alerts" not in w and len(r["result"]["alerts"]) == 1
    assert sqlite3.connect(m.DATA / "price_history.sqlite").execute("SELECT low FROM model_prices").fetchone() == (500,)   # watches add to history
    a.start("watches")
    assert wait(a)["result"]["alerts"] == []                                       # said once
    assert a.remove_watch(w["id"]) == {"ok": True} and a.watchlist()["watches"] == []


def test_watches_keep_1000_lookups(m):
    keys(m)
    m.fake.left = 1010
    a = m.Api()
    a.add_watch({"keyword": "RTX 4070", "category": "gpu", "target": 505})
    a.start("watches")
    r = wait(a)["result"]
    assert "1,000" in r["note"] and not r["watches"][0]["checked"] and not [c for c in m.fake.calls if "item_summary" in c[0]]


def test_saved_listings_through_the_app(m, monkeypatch):
    keys(m)
    m.fake.left = 5000
    a = m.Api()
    row = {"kind": "ebay", "item_id": "1", "title": "MSI RTX 4070 12GB", "url": "https://www.ebay.com/itm/1", "price": 500, "shipping": 0, "category": "gpu"}
    assert a.save_item(row)["key"] == "ebay:1" and a.get_state()["saved_keys"] == ["ebay:1"]
    assert "error" in a.save_item(dict(row, url="https://example.com/x"))
    m.fake.details["1"] = {"itemId": "1", "price": {"value": "450"}, "shippingOptions": [{"shippingCost": {"value": "0"}}], "buyingOptions": ["FIXED_PRICE"]}
    r = a.recheck_saved()
    assert r["saved"][0]["status"] == "changed" and r["saved"][0]["now_total"] == 450 and r["alerts"][0]["kind"] == "price_drop"
    n = len(m.fake.calls)
    assert a.recheck_saved()["alerts"] == [] and len(m.fake.calls) == n            # opened again within the hour: no lookups
    (m.DATA / "cache" / "responses.sqlite").unlink()                               # (as if a few minutes went by)
    a.recheck_saved(force=True)
    assert len(m.fake.calls) > n                                                   # Check again: at once
    assert a.unsave_item("ebay:1") == {"ok": True} and a.get_state()["saved_keys"] == []
    a.save_item(row)
    saved = json.loads((m.DATA / "saved.json").read_text())
    saved["items"][0]["status"] = "gone"
    (m.DATA / "saved.json").write_text(json.dumps(saved))
    assert a.remove_ended() == {"ok": True, "removed": 1} and a.watchlist()["saved"] == []


def test_rechecks_and_watch_checks_keep_the_recent_alerts(m):
    """Phase 8d: alerts is what a run found (for its message); recent is the Watchlist's Recent alerts. Opening the Watchlist rechecks
    saved listings, and a recheck that found nothing used to empty Recent alerts on the Mac and the iPhone."""
    import fcntl
    keys(m)
    m.fake.left = 5000
    a = m.Api()
    a.add_watch({"keyword": "RTX 4070", "category": "gpu", "target": 505})
    a.start("watches")
    r = wait(a)["result"]
    assert len(r["alerts"]) == 1 and [x["title"] for x in r["recent"]] == [r["alerts"][0]["title"]] and r["recent"][0]["id"]
    a.start("watches")
    r = wait(a)["result"]
    assert r["alerts"] == [] and len(r["recent"]) == 1                              # said once, still listed
    a.save_item({"kind": "ebay", "item_id": "1", "title": "MSI RTX 4070 12GB", "url": "https://www.ebay.com/itm/1", "price": 500, "shipping": 0,
                 "category": "gpu"})
    m.fake.details["1"] = {"itemId": "1", "price": {"value": "450"}, "shippingOptions": [{"shippingCost": {"value": "0"}}], "buyingOptions": ["FIXED_PRICE"]}
    d = a.recheck_saved(force=True)
    assert [x["kind"] for x in d["alerts"]] == ["price_drop"] and [x["kind"] for x in d["recent"]] == ["price_drop", "watch"]   # newest first
    d = a.recheck_saved()                                                           # checked a minute ago: nothing to do
    assert d["alerts"] == [] and d["recent"] == a.watchlist()["alerts"] and len(d["recent"]) == 2
    other = open(m.DATA / "busy.lock", "a")                                          # a search or an automatic check is running
    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        d = a.recheck_saved(force=True)
        assert "Another search" in d["note"] and d["alerts"] == [] and len(d["recent"]) == 2
    finally:
        fcntl.flock(other, fcntl.LOCK_UN)
        other.close()


def test_watchlist_trouble_never_breaks_anything(m):
    keys(m)
    (m.DATA / "watches.json").write_text("{broken")
    (m.DATA / "saved.json").write_text("[1, 2]")
    a = m.Api()
    assert a.watchlist()["watches"] == [] and a.get_state()["saved_keys"] == []
    assert (m.DATA / "watches.damaged").read_text() == "{broken"                   # kept, in case it can be rescued
    a.start("parts", {"keyword": "RTX 4070", "category": "gpu"})
    assert wait(a)["state"] == "done"


def test_watches_count_store_deals_as_leads(m, monkeypatch):
    keys(m)
    m.fake.left = 5000
    m.leads = [{"source": "DealNews", "store": "Newegg", "price": 450.0, "url": "https://www.dealnews.com/x.html", "title": "MSI RTX 4070 12GB for $450",
                "posted": "", "expires": "", "category": "gpu", "model": "GeForce RTX 4070", "key": "k"}]
    a = m.Api()
    a.add_watch({"keyword": "RTX 4070", "category": "gpu", "target": 460})
    a.start("watches")
    r = wait(a)["result"]
    assert r["watches"][0]["lead"]["price"] == 450 and r["watches"][0]["best"]["total"] == 500
    assert r["alerts"][0]["body"].startswith("DealNews says $450 at Newegg (target $460).")
    asked = []
    monkeypatch.setattr(m, "gather", lambda *x, **k: asked.append(1))
    a.start("watches")
    assert wait(a)["state"] == "done" and asked == []                              # the deal sites were asked minutes ago


# ---------------------------------------------------------------- Phase 6: notifications and automatic checks
def phase6(m, tmp_path, **settings):
    """An app with fake notifications and a fake launchctl, its settings changed, and eBay keys saved."""
    import fcntl  # noqa: F401  (the lock tests use it)
    from dealhunter.notify import FakeNotifier
    from dealhunter.schedule import Schedule
    from .test_schedule import Mac
    keys(m)
    mac = Mac()
    a = m.Api(notifier=FakeNotifier(), schedule=Schedule(home=tmp_path / "home", uid=501, run=mac))
    a._mac = mac
    if settings:
        assert a.save_settings(settings) == {"ok": True}
    return a


def last_run(m):
    return json.loads((m.DATA / "background.json").read_text())


def test_saving_one_form_keeps_the_other_settings(m, tmp_path):
    a = phase6(m, tmp_path, notify=True, quiet_hours=True, check_every=4)
    assert a.save_settings({"budget_usd": 2500, "min_gpu_vram_gb": 16, "ram_gb": 32, "storage_tb": 1, "zip": "10001"}) == {"ok": True}
    s = m.settings()
    assert s["budget_usd"] == 2500 and s["notify"] and s["quiet_hours"] and s["check_every"] == 4


def test_background_check_off_does_nothing(m, tmp_path):
    a = phase6(m, tmp_path)
    assert m.background_check(a) == 0
    assert last_run(m)["skipped"] == ["this run: automatic checks are off"] and not m.fake.calls
    assert "checked nothing" in (m.DATA / "background.log").read_text()


def test_background_check_runs_watches_and_pops_up(m, tmp_path):
    from datetime import datetime
    a = phase6(m, tmp_path, check_every=2, check_watch=True, notify=True)
    m.fake.left = 5000
    a.add_watch({"keyword": "RTX 4070", "category": "gpu", "target": 505})
    assert m.background_check(a, now=datetime(2026, 11, 30, 14, 0)) == 0
    run = last_run(m)
    assert run["ran"] == ["1 watch"] and run["alerts"] == 1 and run["shown"] == 1 and run["calls"] > 0 and not run["error"]
    assert a._notifier.sent == [("RTX 4070 hit your price", "$500 on eBay (target $505)", "watch")]
    alerts = a.watchlist()["alerts"]
    assert alerts[0]["title"] == "RTX 4070 hit your price" and alerts[0]["shown"] and not alerts[0]["held"]
    assert "checked 1 watch | " in (m.DATA / "background.log").read_text() and "1 alert (1 popped up)" in (m.DATA / "background.log").read_text()
    st = a.auto_status()
    assert st["last"]["calls"] == run["calls"] and st["on"] is False                # no job was set up in this test, so it's off
    m.background_check(a)
    assert len(a._notifier.sent) == 1                                               # the same hit isn't told twice


def test_quiet_hours_hold_alerts_in_the_watchlist(m, tmp_path):
    from datetime import datetime
    a = phase6(m, tmp_path, check_every=2, notify=True, quiet_hours=True)
    m.fake.left = 5000
    a.add_watch({"keyword": "RTX 4070", "category": "gpu", "target": 505})
    m.background_check(a, now=datetime(2026, 11, 30, 23, 30))
    assert a._notifier.sent == [] and last_run(m)["held"] == 1 and a.watchlist()["alerts"][0]["held"]


def test_background_check_keeps_1000_lookups(m, tmp_path):
    a = phase6(m, tmp_path, check_every=2, check_watch=True, check_deals=True, check_compare=True)
    a.add_watch({"keyword": "RTX 4070", "category": "gpu", "target": 505})
    m.fake.left = 900
    m.background_check(a)
    run = last_run(m)
    assert run["ran"] == ["Store deals"]                                             # the deal sites don't use eBay lookups
    assert any("only 900 eBay lookups" in s for s in run["skipped"]) and any(s.startswith("Best deals:") for s in run["skipped"])
    assert not [c for c in m.fake.calls if "item_summary" in c[0]]
    m.fake.left = 1200                                                              # enough for watches, not for a comparison
    m.background_check(a)
    run = last_run(m)
    assert "1 watch" in run["ran"] and "Best deals" not in run["ran"] and any("300 eBay lookups" in s for s in run["skipped"])


def test_background_check_and_app_searches_never_overlap(m, tmp_path):
    import fcntl
    a = phase6(m, tmp_path, check_every=2)
    m.fake.left = 5000
    other = open(m.DATA / "busy.lock", "a")                                          # another process holds the lock
    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert m.background_check(a) == 0 and last_run(m)["skipped"] == ["this run: the app was searching"]
        a.start("parts", {"keyword": "RTX 4070", "category": "gpu"})
        assert "automatic check is running" in wait(a)["error"]
        assert "automatic check is running" in a.recheck_saved(force=True)["note"]
    finally:
        fcntl.flock(other, fcntl.LOCK_UN)
        other.close()
    a.start("parts", {"keyword": "RTX 4070", "category": "gpu"})
    assert wait(a)["state"] == "done"


def test_background_log_keeps_500_lines(m, tmp_path):
    a = phase6(m, tmp_path)
    (m.DATA / "background.log").write_text("".join(f"old {i}\n" for i in range(600)))
    m.background_check(a)
    lines = (m.DATA / "background.log").read_text().splitlines()
    assert len(lines) == 500 and lines[0] == "old 101" and "checked nothing" in lines[-1]


def test_build_drops_from_a_comparison_become_alerts(m, monkeypatch):
    from dealhunter.notify import TAB
    keys(m)
    a = m.Api()
    class Hist:
        def __init__(self, *x): pass
        def swap(self, when, key, total, kind): return total + 40 if kind == "parts" else total - 5
        def record_prices(self, *x): return 0
        def stats(self, *x, **k): return None
    monkeypatch.setattr(m, "History", Hist)
    monkeypatch.setattr(m, "compare", lambda *x, **k: type("C", (), {"errors": [], "searches": [], "missing": [], "builds": [type("B", (), {"total": 1500.0})()],
                                                                       "meeting": [type("L", (), {"total": 1700.0})()]})())
    monkeypatch.setattr(m, "compare_json", lambda *x, **k: {"picks": [], "errors": [], "headline": "", "prebuilts": []})
    out = a._compare(m.Job(), None, m.config())
    assert [x["title"] for x in out["alerts"]] == ["The cheapest parts build dropped $40"] and TAB["build"] == "compare"


def test_notification_settings_ask_permission_once(m, tmp_path):
    from dealhunter.notify import FakeNotifier
    a = phase6(m, tmp_path)
    a._notifier = FakeNotifier(permission="not asked", answer="allowed")
    assert a.set_notifications({"notify": False, "quiet_hours": True}) == {"ok": True} and a._notifier.asked == 0
    assert a.set_notifications({"notify": True}) == {"ok": True, "permission": "allowed", "how": ""} and a._notifier.asked == 1
    assert a.set_notifications({"notify": True, "notify_build": False})["permission"] == "allowed" and a._notifier.asked == 1
    assert m.settings()["quiet_hours"] and not m.settings()["notify_build"]
    a._notifier = FakeNotifier(permission="not asked", answer="denied")
    r = a.set_notifications({"notify": True})
    assert r["permission"] == "denied" and "System Settings > Notifications > PC Deal Hunter" in r["how"]
    assert "error" in a.set_notifications("junk")


def test_test_notification(m, tmp_path):
    from dealhunter.notify import FakeNotifier
    a = phase6(m, tmp_path)
    assert a.test_notification() == {"ok": True, "via": "fake", "phones": 0, "warn": ""} and a._notifier.sent[0][0] == "Notifications are working"
    a._notifier = FakeNotifier(permission="denied")
    assert "System Settings > Notifications > PC Deal Hunter" in a.test_notification()["error"]
    a._notifier = FakeNotifier(works=False)
    assert "didn't show it" in a.test_notification()["error"]
    assert a.notify_status() == {"permission": "allowed", "via": "fake", "how": ""}


def test_automatic_checks_only_from_the_installed_app(m, tmp_path):
    import plistlib
    a = phase6(m, tmp_path)
    r = a.set_auto_check({"check_every": 2, "check_watch": True})
    assert r["error"].endswith("Install the app first: ./build_app.sh --install") and m.settings()["check_every"] == 0   # tests run from source
    a._frozen, a._exe = True, "/opt/pc-deal-hunter/build.noindex/PC Deal Hunter.app/Contents/MacOS/PC Deal Hunter"
    assert "Install the app first" in a.set_auto_check({"check_every": 2})["error"]
    a._exe = "/Applications/PC Deal Hunter.app/Contents/MacOS/PC Deal Hunter"
    assert "at least one thing" in a.set_auto_check({"check_every": 2, "check_watch": False, "check_deals": False, "check_compare": False})["error"]
    r = a.set_auto_check({"check_every": 4, "check_watch": True, "check_deals": True})
    assert r["ok"] and r["auto"]["on"] and r["auto"]["every"] == 4 and r["auto"]["next"]
    job = plistlib.loads(a._schedule.plist.read_bytes())
    assert job["ProgramArguments"] == [a._exe, "--background-check"] and job["StartInterval"] == 14400
    assert m.settings()["check_every"] == 4 and m.settings()["check_deals"]
    assert a.set_auto_check({"check_every": 0})["ok"] and not a._schedule.is_on() and m.settings()["check_every"] == 0
    a._mac.bootstrap = [5, 5]
    assert "didn't start" in a.set_auto_check({"check_every": 2, "check_watch": True})["error"]
    assert m.settings()["check_every"] == 0 and not a._schedule.is_on()             # half on is worse than off
    assert "how often" in a.set_auto_check({"check_every": 3})["error"]


def test_a_clicked_notification_opens_its_tab(m):
    a = m.Api()
    a._clicked("compare")                                                           # the click opened the app: the window isn't ready yet
    assert a.get_state()["open_tab"] == "compare" and a.get_state()["open_tab"] == ""
    a._clicked("nonsense")
    assert a.opened_from_notification() == "watch"                                  # anything unknown opens the Watchlist


# ---------------------------------------------------------------- Phase 7: exporting a build
def test_export_through_the_app(m, tmp_path, monkeypatch):
    saved = json.loads((Path(__file__).parent / "data" / "export_build.json").read_text())
    copied, shown = [], []
    monkeypatch.setattr(m.export, "copy", lambda text: copied.append(text) or True)
    monkeypatch.setattr(m.export, "reveal", lambda p: shown.append(p))
    monkeypatch.setenv("HOME", str(tmp_path))                                       # so Downloads is a test folder
    monkeypatch.setattr(m, "config", lambda real=m.config: {**real(), "location": {"zip": "10001", "tax_rate": 0.06}})   # a 6% example rate
    a = m.Api()
    assert a.export_build("text", saved["build"], saved["label"], saved["when"])["ok"]
    assert copied[-1].startswith("Best value: RX 9070 XT\nPrices from eBay, Nov 30, 2026") and "Total with tax: $1,467.54" in copied[-1]
    assert a.export_build("markdown", saved["build"], saved["label"], saved["when"])["ok"] and copied[-1].startswith("**Best value: RX 9070 XT**")
    r = a.export_build("csv", saved["build"], saved["label"], saved["when"])
    p = Path(r["path"])
    assert p.parent == tmp_path / "Downloads" and p.name.startswith("PC Deal Hunter - Best value RX 9070 XT - ") and shown == [p]
    parts = a.export_build("pcpartpicker", saved["build"], saved["label"], saved["when"])["parts"]
    assert len(parts) == 8 and all(m.link_ok(x["url"]) for x in parts)            # the checklist's links pass open_link's check
    monkeypatch.setattr(m.export, "copy", lambda text: False)
    assert a.export_build("text", saved["build"])["error"] == "Couldn't copy to the clipboard."
    assert "couldn't be read" in a.export_build("text", {"items": []})["error"] and "isn't available" in a.export_build("pdf", saved["build"])["error"]


# ---------------------------------------------------------------- Phase 8a: the phone's server and Settings > iPhone
def test_the_phone_never_gets_keys_or_the_inbox_address(m):
    keys(m)
    (m.DATA / m.INBOX).write_text("ALERTS_IMAP_USER=alerts.box@gmail.com\nALERTS_IMAP_PASSWORD=abcdwxyzabcdwxyz\n")
    a = m.Api()
    assert a.get_state()["inbox"] == "alerts.box@gmail.com"                         # the window shows it
    a._clicked("compare")
    s = json.dumps(a.phone_state())
    assert '"inbox": true' in s and "alerts.box" not in s and "abcdwxyz" not in s and "id-id-id-id" not in s and "secret-secret" not in s
    assert "open_tab" not in s and a.get_state()["open_tab"] == "compare"            # the phone doesn't take the window's notification click


def test_start_only_runs_known_searches(m):
    keys(m)
    assert m.Api().start("delete everything", {})["error"] == "That kind of search isn't available."


def test_export_text_for_the_phone(m, monkeypatch):
    saved = json.loads((Path(__file__).parent / "data" / "export_build.json").read_text())
    monkeypatch.setattr(m.export, "copy", lambda text: pytest.fail("the phone's export must not use the Mac's clipboard"))
    monkeypatch.setattr(m.export, "save_csv", lambda *a, **k: pytest.fail("the phone's export must not save files on the Mac"))
    a, b = m.Api(), (saved["build"], saved["label"], saved["when"])
    assert a.export_text("text", *b)["text"].startswith("Best value: RX 9070 XT\nPrices from eBay, Nov 30, 2026")
    assert a.export_text("markdown", *b)["text"].startswith("**Best value: RX 9070 XT**")
    r = a.export_text("csv", *b)
    assert r["name"].startswith("PC Deal Hunter - Best value RX 9070 XT - ") and r["name"].endswith(".csv") and "Total with tax" in r["text"]
    assert len(a.export_text("pcpartpicker", *b)["parts"]) == 8
    assert "couldn't be read" in a.export_text("text", {"items": []})["error"] and "isn't available" in a.export_text("pdf", *b)["error"]


def test_phone_access_through_the_app(m, tmp_path):
    from .test_phone import EXE, HOST, Fixture
    fx = Fixture(tmp_path)
    a = m.Api(phone=fx.phone)
    st = a.phone_status()
    assert not st["on"] and st["steps"][0] == {"key": "app", "ok": False, "text": "This is the installed app", "link": "",
                                               "fix": "Phone access needs the installed app. Install the app first: ./build_app.sh --install"}
    assert "Install the app first" in a.set_phone_access(True)["error"] and not fx.phone.agent.is_on()     # tests run from source
    assert a.phone_pair() == {"error": "Turn on phone access first."}
    a._frozen, a._exe = True, EXE
    r = a.set_phone_access(True)
    assert r["ok"] and r["on"] and r["server"] and r["address"] == f"https://{HOST}" and r["ready"]
    p = a.phone_pair()
    assert len(p["code"]) == 9 and p["qr"]["size"] > 20 and a.phone_pairing()["waiting"]
    assert fx.phone.store.pair(p["code"], "iPhone")[0]
    w = a.phone_pairing()
    assert not w["waiting"] and [x["name"] for x in w["phones"]] == ["iPhone"] and "hash" not in json.dumps(w)
    assert a.phone_remove(w["phones"][0]["id"]) == {"ok": True} and a.phone_pairing()["phones"] == []
    assert a.save_settings({"phone_awake": True}) == {"ok": True} and a.phone_status()["awake"] is True
    r = a.set_phone_access(False)
    assert r["ok"] and not r["on"] and not fx.phone.agent.is_on() and m.settings()["phone_awake"]          # the setting itself is kept


def test_settings_only_open_fixed_pages(m, monkeypatch):
    opened = []
    monkeypatch.setattr(m.subprocess, "run", lambda cmd, **k: opened.append(cmd))
    a = m.Api()
    assert a.open_fix("dns") == {"ok": True} and opened == [["open", "https://login.tailscale.com/admin/dns"]]
    for bad in ("https://evil.example", ["dns"], None, "file:///etc/passwd"):
        assert a.open_fix(bad) == {"ok": False}
    assert len(opened) == 1



# ---------------------------------------------------------------- Phase 8c: alerts on the iPhone
def push_app(m, tmp_path, **settings):
    """An app with a fake Mac notifier, a paired phone with notifications on, and a fake Apple push service."""
    from dealhunter import notify, phone as ph
    a = phase6(m, tmp_path, **settings)
    store = ph.PhoneStore(m.DATA / "phone.json")
    token, _ = store.pair(store.new_code()[0], "iPhone (Home Screen)")
    pid = store.phone_for(token)["id"]
    a.apple = []
    a._phone = ph.Phone(m.DATA, home=tmp_path / "home", uid=501, run=a._mac)
    a._pusher = notify.PushNotifier(a._phone.store, m.DATA, send=lambda sub, data, key: a.apple.append(json.loads(data)) or 201)
    assert a.push_on(pid, {"endpoint": "https://web.push.apple.com/QOs0hCvO", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}) == {"ok": True}
    return a, pid


def test_background_alerts_reach_the_iphone_with_the_same_rules(m, tmp_path, monkeypatch):
    a, pid = push_app(m, tmp_path, check_every=2, notify=True)
    alerts = [{"kind": "watch", "watch": "w1", "key": "w1:9", "title": f"RX 9070 XT hit your price {i}", "body": "$541 on eBay"} for i in range(5)]
    monkeypatch.setattr(m.Api, "_check_watches", lambda self, job, api, cfg: {"alerts": alerts})
    monkeypatch.setattr(m.Api, "_recheck", lambda self, force=False: {"alerts": [], "calls": 0})
    (m.DATA / "watches.json").write_text(json.dumps({"watches": [{"id": "w1", "keyword": "x", "category": "gpu", "target": 1}]}))
    m.fake.left = 5000
    assert m.background_check(a, now=datetime(2026, 12, 1, 12, 0)) == 0
    assert len(a._notifier.sent) == 3 and len(a.apple) == 3                       # at most 3 on each, the rest grouped
    assert a.apple[0]["open"] == {"tab": "watch", "watch": "w1"} and a.apple[0]["badge"] == 5    # a tap opens the watch; 5 unseen
    assert a.apple[2]["title"] == "3 more alerts" and a.apple[2]["open"] == {"tab": "watch"}
    assert last_run(m)["pushed"] == 3 and "3 sent to the iPhone" in (m.DATA / "background.log").read_text()
    a.alerts_seen(pid)
    assert a._phone.store.load()["phones"][0]["unseen"] == 0


def test_iphone_alerts_respect_quiet_hours_and_the_mac_setting(m, tmp_path, monkeypatch):
    a, pid = push_app(m, tmp_path, check_every=2, quiet_hours=True)
    alerts = [{"kind": "gone", "key": "ebay:1:gone", "title": "Saved: ended", "body": "x"}]
    monkeypatch.setattr(m.Api, "_recheck", lambda self, force=False: {"alerts": alerts, "calls": 1})
    m.fake.left = 5000
    m.background_check(a, now=datetime(2026, 12, 1, 23, 30))
    assert a.apple == [] and a._phone.store.load()["phones"][0]["unseen"] == 1     # waits in the Watchlist, still counted
    m.background_check(a, now=datetime(2026, 12, 1, 12, 0))
    assert a.apple[-1]["open"] == {"tab": "watch", "saved": "ebay:1"} and a.apple[-1]["badge"] == 2
    a.save_settings({"push": False})
    n = len(a.apple)
    m.background_check(a, now=datetime(2026, 12, 1, 12, 0))
    assert len(a.apple) == n                                                        # Also send alerts to my iPhone: off
    assert "Also send alerts to my iPhone" in a.push_test(pid)["error"] and a.push_status(pid)["mac_on"] is False


def test_the_macs_test_notification_reaches_the_iphone(m, tmp_path):
    from dealhunter.notify import FakeNotifier
    a, pid = push_app(m, tmp_path)
    r = a.test_notification()
    assert r["ok"] and r["phones"] == 1 and a.apple[-1]["title"] == "Notifications are working" and "badge" not in a.apple[-1]
    a._notifier = FakeNotifier(permission="denied")
    r = a.test_notification()                                                       # blocked on the Mac, but the phone got it
    assert r["ok"] and r["phones"] == 1 and "blocking" in r["warn"]
    assert a.push_test(pid) == {"ok": True}


def test_the_iphone_turns_its_own_notifications_on_and_off(m, tmp_path):
    a, pid = push_app(m, tmp_path)
    st = a.push_status(pid)
    assert st["on"] and st["mac_on"] and len(st["key"]) == 87 and set(st["settings"]) == {"notify_watch", "notify_saved", "notify_build", "quiet_hours"}
    assert "web.push.apple.com" not in json.dumps(a.phone_status()) and a.phone_status()["phones"][0]["push"] is True
    for bad in ({"endpoint": "https://evil.example/x", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}}, {"endpoint": "http://web.push.apple.com/x"}, "nope"):
        assert "couldn't be read" in a.push_on(pid, bad)["error"]
    assert a.push_off(pid) == {"ok": True} and not a.push_status(pid)["on"]
    assert "isn't paired" in a.push_on("p-nobody", {"endpoint": "https://web.push.apple.com/x", "keys": {"p256dh": "B" * 87, "auth": "a" * 22}})["error"]
