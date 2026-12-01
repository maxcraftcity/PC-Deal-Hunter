"""The Store deals tab's backend and the alert-inbox settings, without a window, a network or a mail server."""
import json
import os
from datetime import datetime, timedelta, timezone

from dealhunter.leads import InboxError
from .test_app import m  # noqa: F401 - the app fixture


def fake_gather(calls):
    def g(cfg, login):
        calls.append(login)
        return {"when": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sources": [{"name": "DealNews: PC parts", "ok": True, "count": 1}],
                "leads": [{"source": "DealNews", "title": "AMD Ryzen 7 9800X3D for $329", "url": "https://www.dealnews.com/1.html", "store": "Newegg",
                           "price": 329.0, "posted": "", "expires": "", "category": "cpu", "model": "Ryzen 7 9800X3D", "perf": None, "vram_gb": None, "key": "1"}]}
    return g


def test_store_deals_are_reused_for_a_while(m, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(m, "gather", fake_gather(calls))
    a = m.Api()
    r = a.store_deals()
    assert r["leads"][0]["store"] == "Newegg" and not r.get("cached") and calls == [None]
    assert a.store_deals()["cached"] and a.store_deals(True)["cached"] and len(calls) == 1   # asked moments ago
    saved = json.loads((m.DATA / "store_deals.json").read_text())
    saved["when"] = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    (m.DATA / "store_deals.json").write_text(json.dumps(saved))
    assert a.store_deals()["cached"] and not a.store_deals(True).get("cached") and len(calls) == 2   # "Check again" after 2 minutes asks again
    a.save_settings(dict(a.get_state()["settings"], min_gpu_vram_gb=20))
    assert not a.store_deals().get("cached") and len(calls) == 3      # new settings change what fits, so it asks again


def test_store_deals_report_problems_instead_of_crashing(m, monkeypatch):  # noqa: F811
    def boom(cfg, login):
        raise RuntimeError("bad feed")
    monkeypatch.setattr(m, "gather", boom)
    assert m.Api().store_deals() == {"error": "Something went wrong (RuntimeError: bad feed)."}
    assert "bad feed" in (m.DATA / "error.log").read_text()


def test_inbox_is_tested_before_it_is_saved(m, monkeypatch):  # noqa: F811
    tried = []

    def check(login):
        tried.append(login)
        if login.password != "goodpassword":
            raise InboxError("The mail server didn't accept that address and app password.")
    monkeypatch.setattr(m, "check_inbox_login", check)
    a = m.Api()
    assert a.get_state()["inbox"] == "" and a.test_inbox() == {"error": "No alert inbox is saved."}
    r = a.save_inbox("deals@gmail.com", "wrong", "")
    assert "Nothing was saved" in r["error"] and not (m.DATA / "inbox.env").exists()
    assert "full email" in a.save_inbox("deals", "x", "")["error"] and len(tried) == 1
    (m.DATA / "store_deals.json").write_text("{}")
    assert a.save_inbox("deals@gmail.com", "good password", "") == {"ok": True, "user": "deals@gmail.com"}
    f = m.DATA / "inbox.env"
    assert oct(os.stat(f).st_mode & 0o777) == "0o600" and "ALERTS_IMAP_HOST=imap.gmail.com" in f.read_text()
    assert not (m.DATA / "store_deals.json").exists()                 # old results didn't include the inbox
    st = a.get_state()
    assert st["inbox"] == "deals@gmail.com" and "bestbuy.com" in st["link_hosts"] and a.test_inbox() == {"ok": True}
    assert m.read_inbox().password == "goodpassword"
    assert a.remove_inbox() == {"ok": True} and not f.exists() and a.get_state()["inbox"] == ""


def test_saved_inbox_is_used_for_store_deals(m, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(m, "gather", fake_gather(calls))
    (m.DATA / "inbox.env").write_text("ALERTS_IMAP_USER=deals@icloud.com\nALERTS_IMAP_PASSWORD=abcd-efgh\nALERTS_IMAP_HOST=\n")
    m.Api().store_deals()
    assert calls[0].host == "imap.mail.me.com" and calls[0].user == "deals@icloud.com"
