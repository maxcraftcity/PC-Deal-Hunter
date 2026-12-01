"""PC Deal Hunter desktop app: a native window (pywebview) around the same search code the CLI uses."""
from __future__ import annotations

import fcntl
import json
import math
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import yaml

from dealhunter.config import ROOT, app_version as config_version
from dealhunter.ebay import Cancelled, EbayClient, EbayDown, EbayError, write_private
from dealhunter import export, notify, phone as ph, watch as wl
from dealhunter.schedule import EVERY, Schedule
from dealhunter.history import History, add_history, view
from dealhunter.leads import LINK_HOSTS, InboxError, check_inbox_login, gather, inbox_login, link_ok
from dealhunter.models import CATEGORIES
from dealhunter.report import report_html
from dealhunter.search import compare, guess_category, search_parts, search_prebuilt
from dealhunter.serialize import compare_json, search_json

DATA = Path(os.environ.get("DEALHUNTER_DATA") or Path.home() / "Library/Application Support/PC Deal Hunter")
UI = ROOT / "app" / "ui.html"
DEFAULTS = {"budget_usd": 1800, "include_tax": True, "min_gpu_vram_gb": 16, "ram_gb": 32, "storage_tb": 1, "include_plain_used": True, "zip": "10001",   # an example ZIP until you enter yours in Settings
            "gpu_nvidia": True, "gpu_amd": True,
            # Settings > Notifications and Settings > Check automatically
            "notify": False, "notify_watch": True, "notify_saved": True, "notify_build": True, "quiet_hours": False, "push": True,
            "check_every": 0, "check_watch": True, "check_deals": False, "check_compare": False,
            # Settings > iPhone
            "phone_awake": False}
SWITCHES = ("include_plain_used", "include_tax", "gpu_nvidia", "gpu_amd", "notify", "notify_watch", "notify_saved", "notify_build", "quiet_hours", "push",
            "check_watch", "check_deals", "check_compare", "phone_awake")
KINDS = ("compare", "watches", "parts", "prebuilt")       # what start() runs
COMPARE_CALLS = 400                       # a full comparison uses about 300 eBay lookups; it only runs with this many to spare
LIMITS = {"budget_usd": (200, 20000, "Budget"), "min_gpu_vram_gb": (4, 32, "Graphics memory"), "ram_gb": (8, 192, "RAM"), "storage_tb": (0.25, 8, "Storage")}
NO_KEYS = "Add your eBay keys first."
INBOX, DEALS, ALERTS, LAST_RUN, BG_LOG, LOCK = "inbox.env", "store_deals.json", "alerts.json", "background.json", "background.log", "busy.lock"
UNWRITABLE = "Couldn't save: the app's data folder isn't writable."
BUSY = "Another search or an automatic check is running right now. Try again in a minute."   # the window, the phone and automatic checks share one lock


def app_version() -> str:
    """From the VERSION file, which build_app.sh also writes into the app's Info.plist."""
    return config_version()


def load_json(path: Path, kind=dict):
    try:
        v = json.loads(path.read_text())
        return v if isinstance(v, kind) else None
    except (OSError, ValueError):
        return None


def clean(v: float):
    return int(v) if float(v).is_integer() else float(v)


def check_settings(s) -> tuple[dict | None, str]:
    """Validated settings, or (None, what's wrong)."""
    out = {}
    if not isinstance(s, dict):
        return None, "Those settings couldn't be read."
    for k, (lo, hi, label) in LIMITS.items():
        try:
            v = float(s[k])
        except (KeyError, TypeError, ValueError):
            return None, f"{label}: enter a number."
        if not math.isfinite(v) or not lo <= v <= hi:
            return None, f"{label}: use a number from {lo:g} to {hi:,}."
        out[k] = clean(v)
    for k in ("min_gpu_vram_gb", "ram_gb"):
        if not isinstance(out[k], int):
            return None, f"{LIMITS[k][2]}: use a whole number."
    out["zip"] = str(s.get("zip", "")).strip()
    if not re.fullmatch(r"\d{5}", out["zip"]) or out["zip"] == "00000":
        return None, "ZIP: use your 5-digit ZIP code."
    for k in SWITCHES:
        out[k] = bool(s.get(k, DEFAULTS[k]))
    if not (out["gpu_nvidia"] or out["gpu_amd"]):
        return None, "Graphics card brand: pick at least one."
    try:
        out["check_every"] = int(s.get("check_every", 0))
    except (TypeError, ValueError):
        out["check_every"] = -1
    if out["check_every"] not in EVERY:
        return None, "Check automatically: pick how often."
    return out, ""


class BusyLock:
    """Held while the app searches and while an automatic check runs, so the app and the background check never run at once.
    Within one process it is shared (a search that is still winding down after Cancel doesn't block the next one).
    macOS lets go of it by itself when a process ends, so a crash can't leave it stuck."""
    _mutex = threading.Lock()
    _held: dict[str, list] = {}               # path -> [open file, holders]

    def __init__(self, path: Path):
        self.path, self.mine = path, False

    def acquire(self) -> bool:
        key = str(self.path)
        with BusyLock._mutex:
            if key in BusyLock._held:
                BusyLock._held[key][1] += 1
                self.mine = True
                return True
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fh = open(self.path, "a")
            except OSError:
                return True                   # no data folder to lock in: nothing to protect either
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                fh.close()
                return False                  # another process (the app, or a background check) has it
            BusyLock._held[key], self.mine = [fh, 1], True
            return True

    def release(self):
        if not self.mine:
            return
        self.mine, key = False, str(self.path)
        with BusyLock._mutex:
            held = BusyLock._held.get(key)
            if not held:
                return
            held[1] -= 1
            if held[1] == 0:
                del BusyLock._held[key]
                try:
                    fcntl.flock(held[0], fcntl.LOCK_UN)
                finally:
                    held[0].close()


def settings() -> dict:
    saved = {k: v for k, v in (load_json(DATA / "settings.json") or {}).items() if k in DEFAULTS}
    ok, _ = check_settings({**DEFAULTS, **saved})
    return ok or dict(DEFAULTS)


def config() -> dict:
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    s = settings()
    for k in ("budget_usd", "include_tax", "min_gpu_vram_gb", "ram_gb", "storage_tb"):
        cfg["target"][k] = s[k]
    cfg["requirements"].update(min_gpu_vram_gb=s["min_gpu_vram_gb"], ram_min_gb=s["ram_gb"], ssd_min_tb=s["storage_tb"])
    cfg["requirements"]["gpu_brands"] = [b for b in ("nvidia", "amd") if s["gpu_" + b]]
    cfg["conditions"]["include_plain_used"] = s["include_plain_used"]
    cfg["location"]["zip"] = s["zip"]
    return cfg


def read_keys() -> tuple[str, str] | None:
    got = {}
    try:
        for line in (DATA / ".env").read_text(errors="replace").splitlines():
            k, _, v = line.partition("=")
            got[k.strip()] = v.strip()
    except OSError:
        return None
    pair = got.get("EBAY_CLIENT_ID", ""), got.get("EBAY_CLIENT_SECRET", "")
    return pair if all(pair) else None


def read_inbox():
    """The saved alert-inbox sign-in, or None."""
    got = {}
    try:
        for line in (DATA / INBOX).read_text(errors="replace").splitlines():
            k, _, v = line.partition("=")
            got[k.strip()] = v.strip()
    except OSError:
        return None
    try:
        return inbox_login(got.get("ALERTS_IMAP_USER", ""), got.get("ALERTS_IMAP_PASSWORD", ""), got.get("ALERTS_IMAP_HOST", ""))
    except InboxError:
        return None


def _minutes_since(iso) -> float | None:
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 60
    except (TypeError, ValueError):
        return None


class Job:
    def __init__(self):
        self.stop = threading.Event()
        self.view = {"state": "running", "text": "Signing in to eBay...", "done": 0, "total": 0}

    def show(self, **kw):
        if not self.stop.is_set():
            self.view = kw


class Api:
    """Methods callable from the window. One search runs at a time. The phone's server (dealhunter/server.py) calls some of them
    too: only the ones in its METHODS list."""

    def __init__(self, notifier=None, schedule=None, phone=None, push=None):
        self._lock = threading.Lock()
        self._deals = threading.Lock()
        self._rechecking = threading.Lock()
        self._job: Job | None = None
        self._watches = wl.Store(DATA / "watches.json", "watches")
        self._saved = wl.Store(DATA / "saved.json", "items")
        self._alerts = wl.Store(DATA / ALERTS, "alerts")
        self._notifier, self._schedule = notifier, schedule or Schedule()
        self._phone = phone or ph.Phone(DATA)
        self._pusher = push                       # notify.PushNotifier, made when first needed
        self._exe, self._frozen = sys.executable, bool(getattr(sys, "frozen", False))
        self._window, self._ready, self._open_tab = None, False, ""     # for a click on a notification

    def _get_notifier(self):
        if self._notifier is None:
            self._notifier = notify.pick()
        return self._notifier

    def _push(self):
        if self._pusher is None:
            self._pusher = notify.PushNotifier(self._phone.store, DATA)
        return self._pusher

    def get_state(self):
        return dict(self._state(), open_tab=self.opened_from_notification())

    def phone_state(self):
        """What the phone starts with: the same as the window, but not the alert inbox's address (only whether there is one),
        and nothing about notification clicks on this Mac."""
        s = self._state()
        s["inbox"] = bool(s["inbox"])
        return s

    def _state(self):
        last = load_json(DATA / "last_compare.json")
        if last and not (isinstance(last.get("picks"), list) and isinstance(last.get("prebuilts"), list) and isinstance(last.get("when"), str)):
            last = None                       # saved by an older version
        inbox = read_inbox()
        return {"settings": settings(), "has_keys": read_keys() is not None, "categories": CATEGORIES, "last": last,
                "tax": config()["location"]["tax_rate"], "link_hosts": list(LINK_HOSTS), "inbox": inbox.user if inbox else "",
                "version": app_version(), "saved_keys": [x.get("key") for x in self._saved.load()["items"]], "auto": self.auto_status()}

    def save_settings(self, s):
        if not isinstance(s, dict):
            return {"error": "Those settings couldn't be read."}
        out, why = check_settings({**settings(), **s})        # a form saves only its own settings and keeps the rest
        if not out:
            return {"error": why}
        try:
            write_private(DATA / "settings.json", json.dumps(out))
        except OSError:
            return {"error": "Couldn't save: the app's data folder isn't writable."}
        return {"ok": True}

    def save_keys(self, cid, secret):
        cid, secret = str(cid or "").strip(), str(secret or "").strip()
        if not re.fullmatch(r"[\w.\-]{10,200}", cid) or not re.fullmatch(r"[\w.\-]{10,200}", secret):
            return {"error": "Paste both the App ID and the Cert ID."}
        r = self._try_keys((cid, secret))     # tested first, so wrong keys never replace working ones
        if "error" in r:
            return {"error": r["error"] + " These keys were not saved."}
        try:
            write_private(DATA / ".env", f"EBAY_CLIENT_ID={cid}\nEBAY_CLIENT_SECRET={secret}\n")
        except OSError:
            return {"error": "The keys work, but couldn't be saved: the app's data folder isn't writable."}
        return {"ok": True}

    def quota(self):
        """eBay calls left today (asking doesn't use one)."""
        keys = read_keys()
        return (EbayClient(config(), DATA, keys=keys, save_token=True).quota() if keys else None) or {}

    def test_keys(self):
        keys = read_keys()
        return self._try_keys(keys) if keys else {"error": NO_KEYS}

    @staticmethod
    def _try_keys(keys):
        try:
            EbayClient(config(), DATA, keys=keys, save_token=False).token(force=True)
            return {"ok": True}
        except EbayError as e:
            return {"error": str(e)}

    def open_link(self, url):
        ok = link_ok(url)                     # https on eBay or a known shop / deal site only
        if ok:
            subprocess.run(["open", "--", str(url)], check=False)
        return {"ok": ok}

    def open_report(self):
        p = DATA / "reports" / "latest.html"
        if not p.exists():
            return {"error": "There is no report yet. Run Best deals first."}
        subprocess.run(["open", str(p)], check=False)
        return {"ok": True}

    def store_deals(self, force=False):
        """Deal-site posts and alert emails that fit the build. Leads only: never used in builds."""
        if not self._deals.acquire(blocking=False):
            return {"error": "Already checking the deal sites."}
        try:
            cfg, s = config(), settings()
            saved = load_json(DATA / DEALS)
            age = _minutes_since(saved.get("when")) if saved and isinstance(saved.get("leads"), list) else None
            fresh = (cfg.get("leads") or {}).get("refresh_minutes", 15)
            if age is not None and 0 <= age < (2 if force else fresh) and saved.get("settings") == s:
                return dict(saved, cached=True)       # the sites were asked moments ago
            res = gather(cfg, read_inbox())
            res["settings"] = s
            try:
                write_private(DATA / DEALS, json.dumps(res))
            except OSError:
                pass
            return res
        except Exception as e:  # noqa: BLE001
            try:
                DATA.mkdir(parents=True, exist_ok=True)
                (DATA / "error.log").write_text(traceback.format_exc())
            except OSError:
                pass
            return {"error": f"Something went wrong ({type(e).__name__}: {e})."}
        finally:
            self._deals.release()

    def save_inbox(self, user, password, host=""):
        try:
            login = inbox_login(user, password, host)
            check_inbox_login(login)          # tested first, so a wrong password never replaces a working one
        except InboxError as e:
            return {"error": f"{e} Nothing was saved."}
        try:
            write_private(DATA / INBOX, f"ALERTS_IMAP_USER={login.user}\nALERTS_IMAP_PASSWORD={login.password}\nALERTS_IMAP_HOST={login.host}\n")
            (DATA / DEALS).unlink(missing_ok=True)
        except OSError:
            return {"error": "The sign-in works, but couldn't be saved: the app's data folder isn't writable."}
        return {"ok": True, "user": login.user}

    def test_inbox(self):
        login = read_inbox()
        if not login:
            return {"error": "No alert inbox is saved."}
        try:
            check_inbox_login(login)
            return {"ok": True}
        except InboxError as e:
            return {"error": str(e)}

    def remove_inbox(self):
        try:
            (DATA / INBOX).unlink(missing_ok=True)
            (DATA / DEALS).unlink(missing_ok=True)
        except OSError:
            return {"error": "Couldn't remove it: the app's data folder isn't writable."}
        return {"ok": True}

    def cancel(self):
        job = self._job
        if job and job.view["state"] == "running":
            job.stop.set()
            job.view = {"state": "cancelled"}  # at once; the search thread stops itself and saves nothing

    def status(self):
        return self._job.view if self._job else {"state": "idle"}

    def start(self, kind, args=None):
        if kind not in KINDS:
            return {"error": "That kind of search isn't available."}
        with self._lock:
            if self._job and self._job.view["state"] == "running":
                return {"error": "A search is already running."}
            keys = read_keys()
            if not keys:
                return {"error": NO_KEYS}
            job = self._job = Job()
        threading.Thread(target=self._run, args=(job, keys, kind, args if isinstance(args, dict) else {}), daemon=True).start()
        return {"ok": True}

    def _run(self, job, keys, kind, a):
        lock = BusyLock(DATA / LOCK)
        if not lock.acquire():
            job.show(state="error", error=BUSY)
            return
        try:
            cfg = config()
            api = EbayClient(cfg, DATA, keys=keys)
            api.stop = job.stop
            result = (self._compare(job, api, cfg) if kind == "compare" else self._check_watches(job, api, cfg) if kind == "watches"
                      else self._search(job, api, cfg, kind, a))
            self._remember_alerts(result.get("alerts"))
            if kind == "watches":                 # alerts is what this check found; recent is the Watchlist's Recent alerts
                result["recent"] = self._recent()
            job.show(state="done", kind=kind, result=result)
        except Cancelled:
            pass
        except (EbayError, ValueError) as e:
            job.show(state="error", error=str(e))
        except Exception as e:  # noqa: BLE001
            try:
                DATA.mkdir(parents=True, exist_ok=True)
                (DATA / "error.log").write_text(traceback.format_exc())
            except OSError:
                pass
            job.show(state="error", error=f"Something went wrong ({type(e).__name__}: {e}).")
        finally:
            lock.release()

    def _search(self, job, api, cfg, kind, a):
        kw = re.sub(r"\s+", " ", str(a.get("keyword") or "")).strip()[:100]
        if not kw:
            raise ValueError("Type something to search for.")
        job.show(state="running", text=f"Searching for {kw}...", done=0, total=0)
        api.token()
        if kind == "parts":
            cat = a.get("category") or guess_category(kw, cfg)
            if cat not in CATEGORIES:
                raise ValueError("Couldn't tell what kind of part that is. Pick one from the menu next to the search box.")
            r = search_parts(api, cfg, kw, cat, auctions=bool(a.get("auctions")))
        else:
            r = search_prebuilt(api, cfg, kw, auctions=bool(a.get("auctions")))
        if r.errors and not r.listings and not r.scanned:
            raise EbayError(r.errors[0].split(": ", 1)[-1])
        out = search_json(r)
        if kind == "parts":
            remember_prices(r.listings, out["listings"])
        return out

    def _compare(self, job, api, cfg):
        c = compare(api, cfg, progress=lambda done, total, text: job.show(state="running", text=text, done=done, total=total))
        bad, n = len(c.errors), len(c.searches)
        if bad and (c.missing or bad > n * 0.25):
            raise EbayError(f"{bad} of {n} searches failed, so your earlier results were kept. Try again in a few minutes.")
        if job.stop.is_set():
            raise Cancelled
        now, s, change = datetime.now(), settings(), {}
        out = compare_json(c, s, f"{now:%b %d, %Y at %I:%M %p}")
        seen = {l.item_id: l for r in c.searches if r.mode == "parts" for l in r.listings}    # every part that passed the filters
        remember_prices(list(seen.values()), build_rows(out))
        if not bad:                           # a failed search would look like a price change
            hist, key = History(DATA / "price_history.sqlite"), json.dumps(s, sort_keys=True)
            for kind, total in (("parts", min((b.total for b in c.builds), default=None)), ("prebuilt", c.meeting[0].total if c.meeting else None)):
                prev = hist.swap(now.isoformat(), "v2-" + kind + key, total, kind) if total else None
                if prev and total:
                    change[kind] = round(total - prev, 2)
        out["change"] = change
        alerts = [{"kind": "build", "key": f"build:{k}:{d}", "url": "", "body": "Open Best deals to see it.",
                   "title": f"{'The cheapest parts build' if k == 'parts' else 'The cheapest matching prebuilt'} dropped {wl.money(-d)}"}
                  for k, d in change.items() if d <= -1]
        try:
            write_private(DATA / "last_compare.json", json.dumps(out))
            write_private(DATA / "reports" / "latest.html", report_html(
                UI.read_text(), {"settings": s, "tax": cfg["location"]["tax_rate"], "last": out, "categories": []}))
        except OSError:
            out["errors"] = out["errors"] + ["These results couldn't be saved: the app's data folder isn't writable."]
        return dict(out, alerts=alerts)


    # ---------------------------------------------------------------- Watchlist
    def watchlist(self):
        """The watches, each with its model's price history, and the saved listings, as last checked. Never fails."""
        try:
            ws, sv = self._watches.load(), self._saved.load()
            hist = History(DATA / "price_history.sqlite")
            for w in ws["watches"]:
                w.pop("alerts", None)             # what has been alerted is the app's business
                if w.get("model_key"):
                    h = view(hist.stats(w["model_key"], "any" if w.get("used") else "new"), (w.get("best") or {}).get("total"))
                    if h:
                        w["history"] = h
            return {"watches": ws["watches"], "checked": ws.get("checked", ""), "saved": sv["items"], "saved_checked": sv.get("checked", ""),
                    "max_watches": wl.MAX_WATCHES, "max_saved": wl.MAX_SAVED, "alerts": self._recent()}
        except Exception:  # noqa: BLE001
            return {"watches": [], "checked": "", "saved": [], "saved_checked": "", "max_watches": wl.MAX_WATCHES, "max_saved": wl.MAX_SAVED}

    def add_watch(self, form):
        cfg = config()
        with self._watches.lock:
            data = self._watches.load()
            w, why = wl.new_watch(form, cfg, data["watches"])
            if not w:
                return {"error": why}
            if not self._watches.save(data):
                return {"error": UNWRITABLE}
        return {"ok": True, "id": w["id"]}

    def remove_watch(self, wid):
        with self._watches.lock:
            data = self._watches.load()
            data["watches"] = [w for w in data["watches"] if w.get("id") != wid]
            if not self._watches.save(data):
                return {"error": UNWRITABLE}
        return {"ok": True}

    def _check_watches(self, job, api, cfg):
        ws = self._watches.load()["watches"]
        if not ws:
            raise ValueError("Add a watch first.")
        saved = load_json(DATA / DEALS) or {}
        age = _minutes_since(saved.get("when"))
        if isinstance(saved.get("leads"), list) and age is not None and 0 <= age < 360 and saved.get("settings") == settings():
            deals = saved                         # deal posts from the last few hours are recent enough
        else:
            job.show(state="running", text="Checking deal sites...", done=0, total=len(ws))
            deals = self.store_deals(False)
        leads = deals["leads"] if isinstance(deals, dict) and isinstance(deals.get("leads"), list) else []
        api.token()
        q, seen = api.quota(), []
        alerts, note = wl.check_watches(api, cfg, ws, leads, settings()["include_plain_used"], q["left"] if q else None, seen=seen,
                                        progress=lambda d, t, label: job.show(state="running", text=label, done=d, total=t))
        if job.stop.is_set():
            raise Cancelled
        remember_prices(seen, [])
        with self._watches.lock:                  # watches added or removed meanwhile are kept as they are
            cur, done = self._watches.load(), {w["id"]: w for w in ws}
            cur["watches"] = [dict(w, **{k: done[w["id"]].get(k) for k in ("checked", "best", "lead", "hit", "note", "alerts")})
                              if w.get("id") in done else w for w in cur["watches"]]
            cur["checked"] = wl.iso(wl.now_utc())
            self._watches.save(cur)
        return dict(self.watchlist(), alerts=alerts, note=note, calls=api.calls)

    def save_item(self, entry):
        e, why = wl.saved_entry(entry)
        if not e:
            return {"error": why}
        with self._saved.lock:
            data = self._saved.load()
            x, why = wl.add_saved(data["items"], e)
            if not x:
                return {"error": why}
            if not self._saved.save(data):
                return {"error": UNWRITABLE}
        return {"ok": True, "key": x["key"]}

    def unsave_item(self, key):
        """Remove a saved listing, by its key (a row's star) or its id (the Watchlist)."""
        with self._saved.lock:
            data = self._saved.load()
            data["items"] = [x for x in data["items"] if key not in (x.get("key"), x.get("id"))]
            if not self._saved.save(data):
                return {"error": UNWRITABLE}
        return {"ok": True}

    def remove_ended(self):
        with self._saved.lock:
            data = self._saved.load()
            keep = [x for x in data["items"] if x.get("status") != "gone"]
            n, data["items"] = len(data["items"]) - len(keep), keep
            if n and not self._saved.save(data):
                return {"error": UNWRITABLE}
        return {"ok": True, "removed": n}

    def recheck_saved(self, force=False):
        """Look up saved eBay listings again: when the tab opens (at most once an hour), or at once with force.
        alerts is what this recheck found; recent is the Watchlist's Recent alerts, which now include them."""
        lock = BusyLock(DATA / LOCK)
        if not lock.acquire():
            r = dict(self.watchlist(), alerts=[], calls=0, note="Another search or an automatic check is running, so saved listings weren't rechecked this time.")
        else:
            try:
                r = self._recheck(force)
            finally:
                lock.release()
            self._remember_alerts(r["alerts"])
        r["recent"] = self._recent()
        return r

    def _recheck(self, force=False):
        keys, data = read_keys(), self._saved.load()
        age = _minutes_since(data.get("checked"))
        due = force or age is None or not 0 <= age < wl.RECHECK_MINUTES
        if not keys or not due or not any(x.get("kind") == "ebay" and x.get("status") != "gone" for x in data["items"]):
            return dict(self.watchlist(), alerts=[], calls=0, note="")
        if not self._rechecking.acquire(blocking=False):
            return dict(self.watchlist(), alerts=[], calls=0, note="Saved listings are already being rechecked.")
        api = None
        try:
            api = EbayClient(config(), DATA, keys=keys)
            q = api.quota()
            alerts, note = wl.recheck_saved(api, data["items"], q["left"] if q else None, max_age=5 if force else wl.ITEM_MAX_AGE)
            with self._saved.lock:
                cur, done = self._saved.load(), {x.get("key"): x for x in data["items"]}
                cur["items"] = [done.get(x.get("key"), x) for x in cur["items"]]
                cur["checked"] = wl.iso(wl.now_utc())
                self._saved.save(cur)
            return dict(self.watchlist(), alerts=alerts, calls=api.calls, note=note)
        except EbayError as e:
            return dict(self.watchlist(), alerts=[], calls=api.calls if api else 0, note=f"Saved listings weren't rechecked: {e}")
        except Exception:  # noqa: BLE001 - saved items fail quietly
            return dict(self.watchlist(), alerts=[], calls=api.calls if api else 0, note="Saved listings couldn't be rechecked this time.")
        finally:
            self._rechecking.release()

    # ---------------------------------------------------------------- exporting a build
    def export_build(self, how, build, label="", when=""):
        """A build from Best deals as text or a Markdown table (copied), a CSV file in Downloads (then shown in Finder),
        or the PCPartPicker searches for its checklist."""
        b = export.clean(build, label, when)
        if not b:
            return {"error": "That build couldn't be read."}
        tax = config()["location"]["tax_rate"]
        if how in ("text", "markdown"):
            text = export.as_text(b, tax) if how == "text" else export.as_markdown(b, tax)
            return {"ok": True, "chars": len(text)} if export.copy(text) else {"error": "Couldn't copy to the clipboard."}
        if how == "csv":
            try:
                path = export.save_csv(b, tax)
            except OSError as e:
                return {"error": f"Couldn't save it in Downloads ({e.strerror or e})."}
            export.reveal(path)
            return {"ok": True, "name": path.name, "path": str(path)}
        if how == "pcpartpicker":
            return {"ok": True, "parts": export.finder(b)}
        return {"error": "That kind of export isn't available."}

    def export_text(self, how, build, label="", when=""):
        """The phone's Export: the same text, Markdown table or CSV, returned instead of copied or saved on the Mac, so the phone
        can share it. Also the PCPartPicker searches."""
        b = export.clean(build, label, when)
        if not b:
            return {"error": "That build couldn't be read."}
        tax = config()["location"]["tax_rate"]
        if how in ("text", "markdown"):
            return {"ok": True, "text": export.as_text(b, tax) if how == "text" else export.as_markdown(b, tax)}
        if how == "csv":
            return {"ok": True, "text": export.as_csv(b, tax), "name": export.csv_path(b, Path("/nonexistent")).name}
        if how == "pcpartpicker":
            return {"ok": True, "parts": export.finder(b)}
        return {"error": "That kind of export isn't available."}

    # ---------------------------------------------------------------- alerts and notifications
    def _recent(self):
        """The Watchlist's Recent alerts: the latest 10, newest first. Never fails."""
        try:
            return self._alerts.load()["alerts"][-10:][::-1]
        except Exception:  # noqa: BLE001
            return []

    def _remember_alerts(self, alerts, shown=False, held=False):
        """Keep the latest 50 alerts for the Watchlist's Recent alerts. Fails quietly."""
        if not alerts:
            return
        try:
            with self._alerts.lock:
                d, now = self._alerts.load(), wl.iso(wl.now_utc())
                d["alerts"] = (d["alerts"] + [{"id": "a" + secrets.token_hex(5), "when": now, "kind": a.get("kind", ""), "title": a.get("title", ""),
                                               "body": a.get("body", ""), "url": a.get("url", ""), "tab": notify.TAB.get(a.get("kind"), "watch"),
                                               "shown": shown, "held": held} for a in alerts])[-50:]
                self._alerts.save(d)
        except Exception:  # noqa: BLE001
            pass

    def clear_alerts(self):
        with self._alerts.lock:
            if not self._alerts.save({"alerts": []}):
                return {"error": UNWRITABLE}
        return {"ok": True}

    def opened_from_notification(self):
        """The tab a clicked notification asked for (once), or ''. The window asks when it opens."""
        self._ready = True
        tab, self._open_tab = self._open_tab, ""
        return tab

    def _clicked(self, tab):
        """A notification was clicked: open its tab, now if the window is ready, else as soon as it is."""
        tab = tab if tab in ("watch", "compare") else "watch"
        if not (self._ready and self._window):
            self._open_tab = tab
            return
        window = self._window

        def go():                                  # never on the main thread: evaluate_js waits for it
            try:
                window.evaluate_js(f"show({json.dumps(tab)})")
                from AppKit import NSApplication
                from PyObjCTools import AppHelper
                AppHelper.callAfter(lambda: NSApplication.sharedApplication().activateIgnoringOtherApps_(True))
            except Exception:  # noqa: BLE001
                pass
        threading.Thread(target=go, daemon=True).start()

    def notify_status(self):
        """For Settings: may the app show notifications, and how it would show them."""
        try:
            n = self._get_notifier()
            p = n.permission()
            return {"permission": p, "via": n.name, "how": notify.ALLOW_HOW if p == "denied" else ""}
        except Exception:  # noqa: BLE001
            return {"permission": "unknown", "via": "", "how": ""}

    def set_notifications(self, d):
        """Settings > Notifications. Turning pop-ups on asks macOS for permission the first time."""
        if not isinstance(d, dict):
            return {"error": "Those settings couldn't be read."}
        r = self.save_settings({k: bool(d[k]) for k in ("notify", "notify_watch", "notify_saved", "notify_build", "quiet_hours", "push") if k in d})
        if r.get("error") or not settings()["notify"]:
            return r
        n = self._get_notifier()
        p = n.permission()
        if p == "not asked":
            p = n.ask()
        return {"ok": True, "permission": p, "how": notify.ALLOW_HOW if p == "denied" else ""}

    def test_notification(self):
        """A test pop-up on this Mac, and on every iPhone that turned notifications on (if Also send alerts to my iPhone is on)."""
        n = self._get_notifier()
        p = n.permission()
        if p == "not asked":
            p = n.ask()
        phones = self._push_all(*notify.TEST)
        why = ("macOS is blocking notifications from PC Deal Hunter. " if p == "denied" else
               "" if n.send(*notify.TEST, "watch") else "macOS didn't show it. ")
        if why and not phones:
            return {"error": why + notify.ALLOW_HOW}
        return {"ok": True, "via": n.name, "phones": phones, "warn": (why + notify.ALLOW_HOW) if why else ""}

    def _push_all(self, title, body) -> int:
        """Send one alert to every iPhone with notifications on. Returns how many it reached. Fails quietly."""
        try:
            pusher = self._push()
            if settings()["push"] and pusher.send(title, body, "watch", badge=False):
                return pusher.sent_to
        except Exception:  # noqa: BLE001
            pass
        return 0

    # ---------------------------------------------------------------- notifications on the iPhone (called by the phone's server,
    # always for the phone that asked: pid comes from its pairing, never from the request)
    def push_status(self, pid):
        """For the phone's More tab: the Mac's public push key, whether this phone and the Mac have iPhone alerts on, and the
        shared alert settings (which alerts, quiet hours)."""
        me = next((x for x in self._phone.store.phones() if x["id"] == pid), {})
        s = settings()
        try:
            key = notify.vapid_key(DATA)[1]
        except Exception:  # noqa: BLE001
            key = ""
        return {"key": key, "on": bool(me.get("push")), "mac_on": s["push"],
                "settings": {k: s[k] for k in ("notify_watch", "notify_saved", "notify_build", "quiet_hours")}}

    def push_on(self, pid, sub):
        clean = notify.push_ok(sub)
        if not clean:
            return {"error": "That notification setup couldn't be read. Turn notifications off and on again."}
        try:
            if not self._phone.store.set_push(pid, clean):
                return {"error": "This phone isn't paired anymore."}
        except OSError:
            return {"error": UNWRITABLE}
        return {"ok": True}

    def push_off(self, pid):
        try:
            self._phone.store.drop_push(pid)
        except OSError:
            return {"error": UNWRITABLE}
        return {"ok": True}

    def push_test(self, pid):
        if not settings()["push"]:
            return {"error": "Your Mac isn't sending alerts to the iPhone. Turn on Also send alerts to my iPhone in Settings › Notifications on the Mac."}
        try:
            pusher = self._push()
            if pusher.send(*notify.TEST, "watch", only=pid, badge=False):
                return {"ok": True}
        except Exception:  # noqa: BLE001
            pass
        return {"error": "Apple's push service didn't take it. Check the Mac is online, then turn notifications off and on again."}

    def alerts_seen(self, pid):
        """The phone opened its Watchlist: its Home Screen badge goes back to zero."""
        try:
            self._phone.store.clear_unseen(pid)
        except OSError:
            pass
        return {"ok": True}

    # ---------------------------------------------------------------- automatic checks
    def auto_status(self):
        """For Settings: whether automatic checks are on, how the last one went, and roughly when the next one is."""
        s, last = settings(), load_json(DATA / LAST_RUN) or {}
        on, nxt = bool(s["check_every"]) and self._schedule.is_on(), ""
        if on:
            try:
                ran = datetime.fromisoformat(last["when"]).timestamp() if last.get("when") else 0
                base = max(self._schedule.plist.stat().st_mtime, ran)
                nxt = datetime.fromtimestamp(base + s["check_every"] * 3600, timezone.utc).isoformat(timespec="seconds")
            except (OSError, ValueError, TypeError):
                pass
        return {"on": on, "every": s["check_every"], "last": last, "next": nxt}

    def set_auto_check(self, d):
        """Settings > Check automatically: save the choices, then turn the background job on, change it, or turn it off."""
        if not isinstance(d, dict):
            return {"error": "Those settings couldn't be read."}
        new = {k: d[k] for k in ("check_every", "check_watch", "check_deals", "check_compare") if k in d}
        merged, why = check_settings({**settings(), **new})
        if not merged:
            return {"error": why}
        every = merged["check_every"]
        if every:
            if not (merged["check_watch"] or merged["check_deals"] or merged["check_compare"]):
                return {"error": "Pick at least one thing to check."}
            why = self._schedule.problem(self._exe, self._frozen)
            if why:
                return {"error": why}
        r = self.save_settings(new)
        if r.get("error"):
            return r
        why = self._schedule.turn_on(self._exe, every) if every else self._schedule.turn_off()
        if why:
            if every:                              # half on is worse than off
                self.save_settings({"check_every": 0})
                self._schedule.turn_off()
            return {"error": why}
        return {"ok": True, "auto": self.auto_status()}

    # ---------------------------------------------------------------- Settings > iPhone (Mac only: the phone's server never offers these)
    def phone_status(self):
        """Phone access: on or off, its address, the checklist, the paired phones and the keep-awake setting. Never fails."""
        try:
            st = self._phone.status(self._exe, self._frozen)
        except Exception:  # noqa: BLE001
            st = {"on": False, "address": "", "ready": False, "steps": [], "server": False, "awake_now": False, "phones": [], "code": ""}
        return dict(st, awake=settings()["phone_awake"])

    def set_phone_access(self, on):
        """Turn phone access on (start the server, publish it on the tailnet) or off (remove all of it)."""
        try:
            why = self._phone.turn_on(self._exe, self._frozen) if on else self._phone.turn_off()
        except Exception as e:  # noqa: BLE001
            why = f"Something went wrong ({type(e).__name__}: {e})."
        return dict(self.phone_status(), error=why) if why else dict(self.phone_status(), ok=True)

    def phone_pair(self):
        """A one-time pairing code for a phone, with its QR code. Only its hash is saved."""
        try:
            return self._phone.new_code()
        except OSError:
            return {"error": UNWRITABLE}

    def phone_pairing(self):
        """While the QR code is on screen: is the code still waiting, and which phones are paired."""
        return {"waiting": bool(self._phone.store.code_pending()), "phones": self._phone.store.phones()}

    def phone_remove(self, pid):
        try:
            self._phone.store.remove(pid)
        except OSError:
            return {"error": UNWRITABLE}
        return {"ok": True}

    def open_fix(self, name):
        """Open one of the fixed pages Settings > iPhone points to (the Tailscale admin console's DNS page, Tailscale's download
        page, or System Settings > Battery)."""
        url = ph.FIXES.get(name) if isinstance(name, str) else None
        if url:
            subprocess.run(["open", url], check=False)
        return {"ok": bool(url)}


def background_check(a: Api | None = None, now: datetime | None = None) -> int:
    """What the LaunchAgent runs: the app's own program with --background-check. No window. Skips the run if the app is searching,
    skips everything that uses eBay when fewer than 1,000 lookups are left today, saves what it finds so the app shows it,
    pops up notifications, and logs one line."""
    a, started, s = a or Api(), time.time(), settings()
    ran, skipped, alerts, calls, error = [], [], [], 0, ""
    lock = BusyLock(DATA / LOCK)
    if not lock.acquire():
        return _finish(a, s, ran, ["this run: the app was searching"], [], 0, "", started, now)
    try:
        keys = read_keys()
        if not s["check_every"]:
            skipped.append("this run: automatic checks are off")
        else:
            cfg = config()
            ebay = EbayClient(cfg, DATA, keys=keys) if keys and (s["check_watch"] or s["check_compare"]) else None
            q = ebay.quota() if ebay else None
            left = q["left"] if q else None
            low = left is not None and left < wl.RESERVE
            if s["check_deals"]:
                r = a.store_deals(False)
                (skipped.append(f"Store deals: {r['error']}") if r.get("error") else ran.append("Store deals"))
            if s["check_watch"]:
                if not keys:
                    skipped.append("watches and saved listings: no eBay keys")
                elif low:
                    skipped.append(f"watches and saved listings: only {left:,} eBay lookups were left today")
                else:
                    ws = a._watches.load()["watches"]
                    if ws:
                        r = a._check_watches(Job(), ebay, cfg)
                        alerts += r["alerts"]
                        ran.append(f"{len(ws)} watch{'es' if len(ws) != 1 else ''}")
                    r = a._recheck()
                    alerts += r["alerts"]
                    calls += r["calls"]
                    if r["calls"]:
                        ran.append("saved listings")
            if s["check_compare"]:
                if not keys:
                    skipped.append("Best deals: no eBay keys")
                elif left is not None and left - ebay.calls < wl.RESERVE + COMPARE_CALLS:
                    skipped.append(f"Best deals: it needs about 300 eBay lookups and only {left - ebay.calls:,} were left today")
                else:
                    out = a._compare(Job(), ebay, cfg)
                    alerts += out.get("alerts", [])
                    ran.append("Best deals")
            calls += ebay.calls if ebay else 0
    except EbayError as e:
        error = str(e)
    except Exception as e:  # noqa: BLE001 - logged, never shown as a crash
        error = f"something went wrong ({type(e).__name__}: {e})"
        try:
            (DATA / "error.log").write_text(traceback.format_exc())
        except OSError:
            pass
    finally:
        lock.release()
    return _finish(a, s, ran, skipped, alerts, calls, error, started, now)


def _finish(a: Api, s: dict, ran, skipped, alerts, calls, error, started, now) -> int:
    """Pop up what's worth it, remember the alerts, and record the run for Settings and the log."""
    try:
        told = notify.deliver(alerts, settings(), a._get_notifier(), now)
    except Exception:  # noqa: BLE001 - notifications fail quietly
        told = {"shown": 0, "held": 0, "why": "notifications didn't work"}
    pushed = {"shown": 0}
    try:                                         # the same alerts to the iPhone, with the same rules
        prefs, pusher = settings(), a._push()
        if prefs["push"] and alerts and pusher.targets():
            a._phone.store.add_unseen(len(notify.wanted(alerts, prefs)))       # the phone's badge counts every new alert
            pushed = notify.deliver(alerts, prefs, pusher, now, switch="push")
    except Exception:  # noqa: BLE001
        pass
    a._remember_alerts(alerts, shown=told["shown"] > 0, held=told["held"] > 0)
    run = {"when": wl.iso(wl.now_utc()), "calls": calls, "alerts": len(alerts), "shown": told["shown"], "held": told["held"], "pushed": pushed["shown"],
           "ran": ran, "skipped": skipped, "error": error, "seconds": round(time.time() - started)}
    try:
        write_private(DATA / LAST_RUN, json.dumps(run))
    except OSError:
        pass
    line = f"{datetime.now():%Y-%m-%d %H:%M}  " + " | ".join(x for x in (
        "checked " + ", ".join(ran) if ran else "checked nothing", f"{calls} eBay calls", f"{len(alerts)} alert{'s' if len(alerts) != 1 else ''}"
        + (f" ({told['shown']} popped up)" if told["shown"] else " (held for quiet hours)" if told["held"] else "")
        + (f", {pushed['shown']} sent to the iPhone" if pushed["shown"] else ""),
        "skipped " + "; ".join(skipped) if skipped else "", "error: " + error if error else "") if x)
    try:
        log = DATA / BG_LOG
        old = log.read_text().splitlines() if log.exists() else []
        write_private(log, "\n".join((old + [line])[-500:]) + "\n")
    except OSError:
        pass
    return 1 if error else 0


def snapshot(window, path: str) -> bool:
    """Saves what the window shows as a PNG (for before-and-after pictures). Never raises."""
    try:
        import AppKit
        from PyObjCTools import AppHelper
        from webview.platforms.cocoa import BrowserView
        view, done = BrowserView.instances[window.uid].webview, threading.Event()

        def save(image, error):
            try:
                if image is not None:
                    rep = AppKit.NSBitmapImageRep.imageRepWithData_(image.TIFFRepresentation())
                    rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {}).writeToFile_atomically_(path, True)
            finally:
                done.set()
        AppHelper.callAfter(lambda: view.takeSnapshotWithConfiguration_completionHandler_(None, save))
        return done.wait(15) and Path(path).exists()
    except Exception:  # noqa: BLE001 - pictures are a convenience, never a reason to fail
        return False


def remember_prices(listings, rows: list[dict]) -> None:
    """Save the price of every part model these listings show, then give the part rows their price history.
    Fails quietly: history must never break a search."""
    try:
        hist = History(DATA / "price_history.sqlite")
        hist.record_prices(listings)
        add_history(rows, hist)
    except Exception:  # noqa: BLE001
        pass


def build_rows(out: dict) -> list[dict]:
    """Every part row of every build in a comparison (as plain data)."""
    builds = [p.get("build") for p in out.get("picks", [])] + [out.get("cheapest"), out.get("over")]
    return [i for b in builds if b for i in b["items"]]


def selftest(window, api, out: str, keyword: str, shots: str | None = None, shoot=snapshot):
    """Drive the real window without a person: used to check the packaged app.
    With shots (a folder), it also saves a picture of every tab there."""
    import time

    class Log(list):                          # written as it goes, so a hang still leaves evidence
        def append(self, x):
            super().append(x)
            Path(out).write_text("\n".join(self))
    js, log = window.evaluate_js, Log()

    def wait(limit):
        for _ in range(int(limit * 2)):
            time.sleep(0.5)
            if api.status()["state"] != "running":
                break
        time.sleep(1.5)

    def shot(name, scroll_to=None):
        if not shots:
            return
        if scroll_to:                         # a section further down the page, just below the header
            if not js("(()=>{const e=document.querySelector(" + json.dumps(scroll_to) + ");if(!e)return false;"
                      "scrollTo(0,e.getBoundingClientRect().top+scrollY-70);return true})()"):
                return
        time.sleep(0.6)
        # a window behind others doesn't run its 120 ms fades, so finish them, or a picture can catch a button halfway
        js("document.getAnimations().forEach(a=>{try{if(a instanceof CSSTransition)a.finish()}catch(e){}})")
        Path(shots).mkdir(parents=True, exist_ok=True)
        log.append(f"picture {name}: " + ("saved" if shoot(window, str(Path(shots) / f"{name}.png")) else "failed"))
    try:
        time.sleep(2)
        log.append("tabs: " + str(js("[...document.querySelectorAll('nav button')].map(b=>b.textContent).join()")))
        log.append("setup shown: " + str(js("!document.getElementById('needkeys').hidden")))
        log.append("text selectable: " + str(js("getComputedStyle(document.querySelector('main')).webkitUserSelect")))
        shot("1-best-deals")
        shot("2-best-deals-choices", ".cards")
        shot("3-best-deals-parts-list", "#h_parts")
        shot("4-best-deals-near-misses", "#h_near")
        js("scrollTo(0,0)")
        for n, (tab, box, kw) in enumerate((("parts", "partsKw", keyword), ("prebuilt", "preKw", "RX 7800 XT"))):
            js(f"show('{tab}');document.getElementById('{box}').value={json.dumps(kw)};void run('{tab}')")
            wait(120)
            log.append(f"{tab}: {api.status()['state']} rows=" + str(js(f"document.querySelectorAll('#{tab}Out .item').length"))
                       + " first=" + str(js(f"(document.querySelector('#{tab}Out .item')||{{}}).innerText")))
            log.append("  error box: " + str(js("document.getElementById('error').innerText")))
            shot(("5-parts", "6-prebuilts")[n])
        js("show('compare');scrollTo(0,0);void run('compare')")
        time.sleep(4)
        log.append("progress: " + str(js("document.getElementById('progText').textContent")))
        shot("7-searching")
        js("cancel()")
        time.sleep(1.5)
        log.append("after cancel: " + api.status()["state"] + " | " + str(js("document.getElementById('notice').innerText")))
        if os.environ.get("DEALHUNTER_SELFTEST_FULL"):
            t0 = time.time()
            js("void run('compare')")
            wait(400)
            log.append(f"compare: {api.status()['state']} in {time.time() - t0:.0f}s " + str(js("document.getElementById('compareOut').innerText"))[:2500])
            log.append("error box: " + str(js("document.getElementById('error').innerText")))
        if shots:
            js("show('deals')")
            for _ in range(60):                   # the deal sites take about 15 seconds
                time.sleep(0.5)
                if js("!dealsBusy"):
                    break
            log.append("store deals: rows=" + str(js("document.querySelectorAll('#dealsOut .item').length")))
            shot("8-store-deals")
            js("show('settings')")
            shot("9-settings")
        log.append("js errors: " + str(js("JSON.stringify(window.__errs)")))
        if shots:                                 # the saved web-page report, drawn from the same page
            state = api.get_state()
            if state.get("last"):
                window.load_html(report_html(UI.read_text(), {"settings": state["settings"], "tax": state["tax"], "last": state["last"], "categories": []}))
                time.sleep(3)
                log.append("report js errors: " + str(js("JSON.stringify(window.__errs)")))
                shot("10-report")
    except Exception:  # noqa: BLE001
        log.append(traceback.format_exc())
    window.destroy()


def main():
    if "--background-check" in sys.argv[1:]:     # run by the LaunchAgent: no window, no Dock icon
        try:
            from AppKit import NSApplication
            NSApplication.sharedApplication().setActivationPolicy_(2)
        except Exception:  # noqa: BLE001
            pass
        sys.exit(background_check())
    if "--serve" in sys.argv[1:]:                # run by the phone-access LaunchAgent: no window, no Dock icon (never touches AppKit)
        from dealhunter import server
        sys.exit(server.run(Api(), DATA, lambda: settings()["phone_awake"]))
    if {"--notify-status", "--test-notification"} & set(sys.argv[1:]):   # for checking a build: how this copy notifies, and whether macOS allows it
        n = notify.pick()
        sent = n.send(*notify.TEST, "watch") if "--test-notification" in sys.argv[1:] else None
        try:                                     # and whether this copy can send alerts to the iPhone (Web Push)
            import pywebpush  # noqa: F401
            push = True
        except Exception:  # noqa: BLE001
            push = False
        print(json.dumps({"via": n.name, "permission": n.permission(), "sent": sent, "push": push}))
        sys.exit(0 if sent is not False else 1)
    import webview
    api = Api()
    notify.listen_for_clicks(api._clicked)     # before the app finishes starting, so a click that opened it is heard
    w = webview.create_window("PC Deal Hunter", html=UI.read_text(), js_api=api, width=1180, height=860, min_size=(720, 520),
                              background_color="#0B0C0E", text_select=True, zoomable=True)
    api._window = w
    try:                                   # dark title bar to match the window
        from AppKit import NSAppearance, NSApplication
        NSApplication.sharedApplication().setAppearance_(NSAppearance.appearanceNamed_("NSAppearanceNameDarkAqua"))
    except Exception:  # noqa: BLE001 - cosmetic only
        pass
    out = os.environ.get("DEALHUNTER_SELFTEST")
    webview.start(selftest, (w, api, out, "RX 7800 XT", os.environ.get("DEALHUNTER_SHOTS"))) if out else webview.start()


if __name__ == "__main__":
    main()
