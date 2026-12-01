"""Headless check of the iPhone app (Phase 8d).

Loads app/mobile.html from the real phone server (dealhunter/server.py) into a hidden WebKit window the size of an iPhone, as the
Home Screen app, in front of the real Api with made-up data: a throwaway data folder, a fake eBay, made-up store deals, and no
network. It pairs the way a phone does (the Mac's QR link), then visits every tab:
  Deals: opens a build and its Export sheet.   Search: runs a parts search, opens a result and the filters.
  Watchlist: opens a watch and the "Watch a price" sheet.   Store deals: picks a store and opens a deal.
  More: the help sheet.
At the end it stops the server, to see the "not reachable" banner. It writes what it saw as JSON, and pictures if asked.

tests/test_phone_page.py runs it and checks the result. By hand:
    .venv/bin/python -m tests.phone_page out.json [folder for pictures]

Nothing here touches the real data folder, eBay, Tailscale or the network. Its window has no Dock icon and never takes the
focus. The page's own security policy stays on: the checks talk to WebKit directly instead of through eval."""
from __future__ import annotations

import dataclasses
import importlib.util
import json
import math
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IPHONE = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.1 "
          "Mobile/15E148 Safari/604.1")
# Run in the page before its own script: it's the Home Screen app, anything the security policy blocks is written down, links to
# other sites are written down instead of opened, and small helpers for the checks. A hidden window gets no animation frames and never finishes a transition, so frames come from a
# timer here (screens and sheets slide in on the second frame), and nothing slides: they appear at once.
PAGE_START = """Object.defineProperty(Navigator.prototype,'standalone',{get(){return true},configurable:true});
if(document.visibilityState==='hidden'){window.requestAnimationFrame=f=>setTimeout(()=>f(performance.now()),16);
 addEventListener('DOMContentLoaded',()=>{const s=document.createElement('style');s.textContent='*,*::before,*::after{transition:none!important;animation:none!important}';document.head.append(s)})}
window.__csp=[];document.addEventListener('securitypolicyviolation',e=>__csp.push(e.violatedDirective+' '+e.blockedURI));
window.__links=[];const out_=u=>{try{return new URL(u,location.href).origin!==location.origin}catch{return true}};
const click_=HTMLAnchorElement.prototype.click;HTMLAnchorElement.prototype.click=function(){if(out_(this.href)){__links.push(this.href);return}return click_.call(this)};
document.addEventListener('click',e=>{const a=e.target.closest&&e.target.closest('a[href]');if(a&&out_(a.href)){e.preventDefault();__links.push(a.href)}},true);
window.open=u=>{__links.push(String(u));return null};
window.__chk={
 txt:e=>e?e.innerText.replace(/\\s+/g,' ').trim():null,
 q:(s,r)=>(r||document).querySelector(s), n:(s,r)=>(r||document).querySelectorAll(s).length,
 screen:()=>{const s=document.querySelectorAll('section.screen');return s.length?s[s.length-1]:null},
 sheet:()=>{const s=document.querySelectorAll('.sheet');return s.length?s[s.length-1]:null},
 tap:(s,r)=>{const e=typeof s==='string'?(r||document).querySelector(s):s;if(!e)return false;e.click();return true},
 tapText:(s,t,r)=>{const e=[...(r||document).querySelectorAll(s)].find(x=>x.innerText.includes(t));if(!e)return false;e.click();return true}};"""
FEEDS = [{"name": "DealNews", "kind": "feed", "ok": True, "count": 3, "error": ""},
         {"name": "Tom's Hardware", "kind": "feed", "ok": True, "count": 1, "error": ""}]
WATCHES = [{"keyword": "RTX 4070", "category": "gpu", "target": 505}, {"keyword": "RX 9070 XT", "category": "gpu", "target": 450}]
SAVED = {"kind": "ebay", "item_id": "1", "title": "MSI RTX 4070 12GB", "url": "https://www.ebay.com/itm/1", "price": 500, "shipping": 0,
         "category": "gpu"}
# Made-up prebuilts: one that meets the target, one near miss.
PREBUILTS = [("Gaming PC Ryzen 7 7700X RX 9070 XT 16GB 32GB RAM 1TB NVMe", 1490,
              {"gpu": "RX 9070 XT", "cpu_known": True, "cpu": "Ryzen 7 7700X", "ram_gb": 32, "storage_tb": 1, "ssd_tb": 1}),
             ("Gaming PC Ryzen 5 7600 RX 7800 XT 16GB 16GB RAM 1TB", 1150,
              {"gpu": "RX 7800 XT", "cpu_known": True, "cpu": "Ryzen 5 7600", "ram_gb": 16, "storage_tb": 1, "ssd_tb": 1})]


def leads():
    from dealhunter.leads import Lead
    now = datetime.now(timezone.utc)
    ago = lambda h: (now - timedelta(hours=h)).isoformat()
    return [dataclasses.asdict(x) for x in (
        Lead("DealNews", "XFX Radeon RX 7800 XT 16GB Graphics Card for $419", "https://www.dealnews.com/a.html", "Newegg", 419.0, ago(3),
             (now + timedelta(days=1)).isoformat(), "gpu", "Radeon RX 7800 XT", 100, 16, "a"),
        Lead("DealNews", "Samsung 990 PRO 2TB NVMe SSD for $139", "https://www.dealnews.com/b.html", "Best Buy", 139.0, ago(5), "", "ssd",
             "990 PRO", None, None, "b"),
        Lead("Tom's Hardware", "Corsair RM850e 850W power supply drops to $89", "https://www.tomshardware.com/c", "Amazon", 89.0, ago(9), "",
             "psu", "RM850e", None, None, "c"),
        Lead("PCPartPicker alert", "AMD Ryzen 7 7700X is $165 at Newegg", "https://pcpartpicker.com/d", "Newegg", 165.0, ago(20), "", "cpu",
             "Ryzen 7 7700X", None, None, "d"))]


def load_app(data: Path):
    """app/main.py with its data folder in data, a fake eBay and made-up store deals (the same way tests/test_app.py does it)."""
    os.environ["DEALHUNTER_DATA"] = str(data)
    spec = importlib.util.spec_from_file_location("appmain", ROOT / "app" / "main.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DATA.mkdir(parents=True, exist_ok=True)
    from dealhunter.ebay import EbayClient
    from tests.test_ebay import Fake, item
    fake = Fake([item(1, "MSI RTX 4070 12GB", 500, itemWebUrl="https://www.ebay.com/itm/1"),
                 item(2, "ASUS Dual GeForce RTX 4070 12GB", 515, itemWebUrl="https://www.ebay.com/itm/2")])
    fake.left = 5000
    real = EbayClient.__init__
    EbayClient.__init__ = lambda self, cfg, root, session=None, **k: real(self, cfg, root, fake, **k)
    EbayClient._wait = lambda self, s: None
    made_up = leads()
    mod.gather = lambda *a, **k: {"leads": made_up, "sources": FEEDS, "when": datetime.now(timezone.utc).isoformat()}
    return mod, fake


def seed(mod, fake):
    """Saved results like a real Mac's: a comparison with builds and prebuilts, 30 days of prices, watches with an alert, a saved
    listing whose price dropped. Made with the app's own code from made-up listings."""
    from dealhunter import plan
    from dealhunter.history import History
    from dealhunter.prebuilt import judge
    from dealhunter.search import Comparison, choose, fastest_under, flag_prices, ladder
    from dealhunter.serialize import compare_json
    from tests.conftest import PARTS, ident, mk
    (mod.DATA / ".env").write_text("EBAY_CLIENT_ID=made-up-id\nEBAY_CLIENT_SECRET=made-up-secret\n")
    cfg = mod.config()
    parts = [dataclasses.replace(ident(cfg, c, t, p, i), url=f"https://www.ebay.com/itm/{100 + i}") for i, (c, t, p) in enumerate(PARTS)]
    hist = History(mod.DATA / "price_history.sqlite")
    for n in range(30, 0, -1):
        hist.record_prices([dataclasses.replace(l, price=round(l.price * (1.08 + 0.06 * math.sin(n / 3)), 2)) for l in parts],
                           (date.today() - timedelta(days=n)).isoformat())
    flag_prices(parts, cfg)
    builds, c = ladder(parts, cfg)
    fastest = fastest_under(builds, c, cfg, plan.cap(cfg))
    pre = []
    for i, (title, price, specs) in enumerate(PREBUILTS):
        p = mk("prebuilt", title, price, item_id=f"p{i}")
        p.url, p.specs = f"https://www.ebay.com/itm/9{i}", dict(specs)
        judge(p, cfg)
        pre.append(p)
    picks, same = choose(builds, fastest, [p for p in pre if p.verdict == "meets"], cfg)
    out = compare_json(Comparison(builds, fastest, pre, [], [], picks, same, None, 0), mod.settings(), f"{datetime.now():%b %d, %Y at %I:%M %p}")
    out["change"] = {"parts": -42.0}
    mod.remember_prices(parts, mod.build_rows(out))
    (mod.DATA / "last_compare.json").write_text(json.dumps(out))
    a = mod.Api()
    for w in WATCHES:
        a.add_watch(w)
    a.start("watches")
    for _ in range(200):
        if a.status()["state"] != "running":
            break
        time.sleep(0.05)
    a.save_item(SAVED)
    fake.details["1"] = {"itemId": "1", "price": {"value": "450"}, "shippingOptions": [{"shippingCost": {"value": "0"}}],
                         "buyingOptions": ["FIXED_PRICE"]}
    a.recheck_saved(force=True)
    return a


class Recorder:
    """Stands in front of the Api to write down which methods the phone called."""

    def __init__(self, api):
        self._api, self.called = api, []

    def __getattr__(self, name):
        got = getattr(self._api, name)
        if callable(got):
            def call(*a):
                self.called.append(name)
                return got(*a)
            return call
        return got


class Page:
    def __init__(self, w, shots: str | None, snapshot):
        self.w, self.shots, self.snapshot = w, shots, snapshot

    def js(self, expr: str):
        raw = self.w.run_js("JSON.stringify((()=>{try{return(" + expr + ")}catch(e){return{jsError:String(e)}}})())")
        try:
            return json.loads(raw) if isinstance(raw, str) else None
        except ValueError:
            return None

    def until(self, expr: str, secs: float = 10):
        end = time.time() + secs
        while time.time() < end:
            v = self.js(expr)
            if v and not (isinstance(v, dict) and "jsError" in v):
                return v
            time.sleep(0.15)
        v = self.js(expr)
        return None if isinstance(v, dict) and "jsError" in v else v

    def settle(self):
        time.sleep(0.45)                       # pushed screens and sheets slide in over about 0.4 s

    def picture(self, name: str):
        if self.shots:
            Path(self.shots).mkdir(parents=True, exist_ok=True)
            self.settle()
            self.snapshot(self.w, str(Path(self.shots) / f"{name}.png"))


def drive(w, srv, store, rec, url: str, out: Path, shots: str | None, snapshot):
    """Runs on pywebview's worker thread. Writes the result as it goes, so a hang still leaves what was seen."""
    seen: dict = {"started": False, "error": None}

    t0 = time.time()

    def note(**kw):
        seen.update(kw)
        seen.setdefault("seconds", {}).update({k: round(time.time() - t0, 1) for k in kw if isinstance(kw[k], dict)})
        out.write_text(json.dumps(seen, indent=1, ensure_ascii=False))
    p = Page(w, shots, snapshot)
    C = "__chk"
    try:
        from PyObjCTools import AppHelper
        from webview.platforms.cocoa import BrowserView
        import WebKit
        ready = threading.Event()

        def add_script():
            try:
                view = BrowserView.instances[w.uid].webview
                view.configuration().userContentController().addUserScript_(
                    WebKit.WKUserScript.alloc().initWithSource_injectionTime_forMainFrameOnly_(PAGE_START, 0, True))
                prefs = view.configuration().preferences()     # WebKit slows timers in hidden windows to once a second
                if prefs.respondsToSelector_(b"_setHiddenPageDOMTimerThrottlingEnabled:"):
                    prefs._setHiddenPageDOMTimerThrottlingEnabled_(False)
            finally:
                ready.set()
        AppHelper.callAfter(add_script)
        ready.wait(10)
        w.load_url(url)
        if not p.until("document.readyState==='complete'&&!!document.getElementById('tabbar')&&location.port==" + json.dumps(url.split(':')[2].split('/')[0]), 20):
            return note(error="The page didn't load.")
        note(started=True, standalone=p.js("STANDALONE"))

        # pairing, from the Mac's QR link
        paired = p.until("document.getElementById('pairing').hidden&&!pairingShown&&started&&__chk.n('#dealsOut .row')>0", 15)
        note(paired=bool(paired), phones=[x["name"] for x in store.phones()], url_after=p.js("location.pathname+location.hash"))
        p.picture("1-deals")

        # Deals: the choices, then a build and its Export sheet
        deals = {"title": p.js(f"{C}.txt({C}.q('#p_deals h1.large'))"), "rows": p.js(f"{C}.n('#dealsOut .row.tap')"), "text": p.js(f"{C}.txt({C}.q('#dealsOut'))")}
        p.js(f"{C}.tap([...document.querySelectorAll('#dealsOut .row.tap')].find(r=>/build/i.test(r.innerText))||'#dealsOut .row.tap')")
        p.until(f"{C}.screen()&&{C}.screen().classList.contains('in')")
        p.picture("2-build")
        deals["screen"] = p.js(f"{C}.screen().dataset.title")
        deals["screen_text"] = p.js(f"{C}.txt({C}.screen())")
        deals["screen_parts"] = p.js(f"{C}.n('.row',{C}.screen())")
        deals["charts"] = p.js(f"{C}.n('svg[class*=spark]',{C}.screen())")
        p.js(f"{C}.tap('[aria-label=Export]',{C}.screen())")
        p.until(f"{C}.sheet()&&{C}.sheet().classList.contains('in')")
        p.picture("3-export")
        deals["sheet"] = p.js(f"{C}.sheet().getAttribute('aria-label')")
        deals["sheet_text"] = p.js(f"{C}.txt({C}.sheet())")
        p.js(f"{C}.tapText('.sheet .head button','Done')")
        p.until("!document.querySelector('.sheet')")
        p.js(f"{C}.tap('.bar .navb',{C}.screen())")
        deals["back"] = bool(p.until("!document.querySelector('section.screen')"))
        note(deals=deals)

        # Search: a parts search through the Mac, a result, and the filters
        p.js(f"{C}.tap('#tabbar button[data-t=search]')")
        p.until("tab==='search'")
        p.js("(document.getElementById('kw').value='RTX 4070',document.getElementById('kw').form.requestSubmit(),true)")
        found = p.until(f"{C}.n('#searchOut .row.tap')>0&&!busy", 20)
        p.picture("4-search")
        search = {"title": p.js(f"{C}.txt({C}.q('#p_search h1.large'))"), "modes": p.js("[...document.querySelectorAll('#seg button')].map(b=>b.innerText)"),
                  "rows": p.js(f"{C}.n('#searchOut .row.tap')") if found else 0, "first": p.js(f"{C}.txt({C}.q('#searchOut .row.tap'))"),
                  "error": p.js(f"{C}.txt({C}.q('#searchErr'))"), "mac": {k: v for k, v in rec._api.status().items() if k != "result"},
                  "toast": p.js(f"{C}.txt({C}.q('#toast'))")}
        p.js(f"{C}.tap('#searchOut .row.tap')")
        p.until(f"{C}.screen()&&{C}.screen().classList.contains('in')")
        search["screen"], search["screen_text"] = p.js(f"{C}.screen()&&{C}.screen().dataset.title"), p.js(f"{C}.txt({C}.screen())")
        p.js(f"{C}.tap('.bar .navb',{C}.screen())")
        p.until("!document.querySelector('section.screen')")
        p.js(f"{C}.tap('#filt')")
        p.until(f"{C}.sheet()&&{C}.sheet().classList.contains('in')")
        search["filters"] = p.js(f"{C}.sheet()&&{C}.sheet().getAttribute('aria-label')")
        p.js(f"{C}.tapText('.sheet .head button','Done')")
        p.until("!document.querySelector('.sheet')")
        note(search=search)

        # Watchlist: alerts, watches and the saved listing, a watch, and the "Watch a price" sheet
        p.js(f"{C}.tap('#tabbar button[data-t=watch]')")
        p.until(f"tab==='watch'&&{C}.n('#watchOut .row')>0", 15)
        p.picture("5-watchlist")
        watch = {"title": p.js(f"{C}.txt({C}.q('#p_watch h1.large'))"), "rows": p.js(f"{C}.n('#watchOut .row')"),
                 "text": p.js(f"{C}.txt({C}.q('#watchOut'))"), "alerts": p.js("(WL&&WL.alerts||[]).length"),
                 "mac_alerts": len(rec._api.watchlist()["alerts"])}
        p.js(f"{C}.tapText('#watchOut .row.tap','hit your price')")      # an alert opens its listing (written down here, not opened)
        watch["alert_opens"] = p.js("__links.slice(-1)[0]||null")
        p.js(f"{C}.tapText('#watchOut .row.tap','new only · target $505')")
        p.until(f"{C}.screen()&&{C}.screen().classList.contains('in')")
        watch["screen"], watch["screen_text"] = p.js(f"{C}.screen()&&{C}.screen().dataset.title"), p.js(f"{C}.txt({C}.screen())")
        p.js(f"{C}.tap('.bar .navb',{C}.screen())")
        p.until("!document.querySelector('section.screen')")
        p.js(f"{C}.tap('#p_watch [aria-label=\"Watch a price\"]')")
        p.until(f"{C}.sheet()&&{C}.sheet().classList.contains('in')")
        watch["sheet"] = p.js(f"{C}.sheet()&&{C}.sheet().getAttribute('aria-label')")
        p.js(f"{C}.tap('.backdrop')")
        p.until("!document.querySelector('.sheet')")
        note(watch=watch)

        # Store deals: every deal, one store, and a deal
        p.js(f"{C}.tap('#tabbar button[data-t=store]')")
        p.until(f"tab==='store'&&{C}.n('#storeOut .row')>0", 15)
        p.picture("6-store-deals")
        deal_rows = "[...document.querySelectorAll('#storeOut .row.tap')].filter(r=>!r.innerText.includes('Where these come from')).length"
        store_ = {"title": p.js(f"{C}.txt({C}.q('#p_store h1.large'))"), "rows": p.js(deal_rows),
                  "stores": p.js("[...document.getElementById('storeSel').options].map(o=>o.text)"), "sub": p.js(f"{C}.txt({C}.q('#storeSub'))")}
        p.js("(()=>{const s=document.getElementById('storeSel');s.value=[...s.options].find(o=>o.text.startsWith('Newegg')).value;"
             "s.dispatchEvent(new Event('change'));return true})()")
        store_["newegg_rows"] = p.js(deal_rows)
        p.js(f"{C}.tap('#storeOut .row.tap')")
        p.until(f"{C}.screen()&&{C}.screen().classList.contains('in')")
        store_["screen"], store_["screen_text"] = p.js(f"{C}.screen()&&{C}.screen().dataset.title"), p.js(f"{C}.txt({C}.screen())")
        p.js(f"{C}.tap('.bar .navb',{C}.screen())")
        p.until("!document.querySelector('section.screen')")
        note(store=store_)

        # More: the connection, notifications, what you're looking for, and the help sheet
        p.js(f"{C}.tap('#tabbar button[data-t=more]')")
        p.until(f"tab==='more'&&!/Checking…/.test({C}.txt({C}.q('#moreOut')))", 10)
        p.picture("7-more")
        more = {"title": p.js(f"{C}.txt({C}.q('#p_more h1.large'))"), "text": p.js(f"{C}.txt({C}.q('#moreOut'))")}
        p.js(f"{C}.tapText('#moreOut .row.tap','When your Mac')")
        p.until(f"{C}.sheet()&&{C}.sheet().classList.contains('in')")
        more["sheet"] = p.js(f"{C}.sheet()&&{C}.sheet().getAttribute('aria-label')")
        p.js(f"{C}.tapText('.sheet .head button','Done')")
        p.until("!document.querySelector('.sheet')")
        note(more=more)

        # The Mac goes away (its open connections too): Deals keeps its results, with the banner
        srv.shutdown()
        srv.server_close()
        for c in srv.opened:
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        p.js(f"{C}.tap('#tabbar button[data-t=deals]')")
        p.js("(api('get_state').catch(()=>{}),true)")
        away = p.until("!document.getElementById('away').hidden&&document.getElementById('awayText').textContent", 10)
        p.picture("8-not-reachable")
        note(away=away, away_rows=p.js(f"{C}.n('#dealsOut .row.tap')"))
        note(js_errors=p.js("window.__errs"), csp=p.js("window.__csp"), links=p.js("window.__links"), called=sorted(set(rec.called)))
    except Exception:  # noqa: BLE001
        note(error=traceback.format_exc())
    finally:
        w.destroy()


def main(argv: list[str]) -> int:
    if not argv or len(argv) > 2:
        print(__doc__)
        return 2
    out, shots = Path(argv[0]), (argv[1] if len(argv) > 1 else None)
    out.write_text(json.dumps({"started": False, "error": "not started"}))
    tmp = Path(tempfile.mkdtemp(prefix="dh-phone-check-", dir=out.parent))   # next to the result, so even a killed run leaves nothing elsewhere
    try:
        mod, fake = load_app(tmp / "data")
        api = seed(mod, fake)
        from dealhunter import server as sv
        store = api._phone.store
        store.setup(host="mac.tailnet-1234.example", user="me@example.com", published=True)
        code = store.new_code()[0]
        rec = Recorder(api)
        srv = sv.Server(0, rec, store, mod.DATA)
        srv.opened, accept = [], srv.get_request

        def get_request():                     # written down, so the Mac going away can close them
            c = accept()
            srv.opened.append(c[0])
            return c
        srv.get_request = get_request
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        try:
            import webview
            from webview.platforms.cocoa import BrowserView
        except Exception as e:  # noqa: BLE001
            out.write_text(json.dumps({"started": False, "error": f"No WebKit window here: {e!r}"}))
            return 0
        BrowserView.app.setActivationPolicy_(2)   # no Dock icon, and it can never take the focus
        webview.settings["OPEN_EXTERNAL_LINKS_IN_BROWSER"] = False      # never your browser (the page's links are caught first anyway)
        w = webview.create_window("PC Deal Hunter phone check", html="<!doctype html><title>check</title>", width=393, height=852,
                                  hidden=True, background_color="#0B0C0E")
        webview.start(drive, (w, srv, store, rec, f"http://127.0.0.1:{srv.port}/pair#c={code}", out, shots, mod.snapshot),
                      user_agent=IPHONE)
        return 0
    except Exception:  # noqa: BLE001
        seen = json.loads(out.read_text() or "{}")
        seen["error"] = traceback.format_exc()
        out.write_text(json.dumps(seen, indent=1))
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
