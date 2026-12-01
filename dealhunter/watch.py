"""The Watchlist: price watches ("tell me when an RX 9070 XT is under $550") and saved listings ("keep an eye on this one").
Kept in the app's data folder. Never allowed to break a search: a problem means an empty list or a skipped check.
Alerts are returned as plain dicts; the app decides how to show them."""
from __future__ import annotations

import json
import math
import re
import secrets
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import plan
from .catalog import keyword_match, match_table
from .ebay import Cancelled, EbayDown, EbayError, EbayGone, write_private
from .leads import link_ok
from .models import CATEGORIES
from .search import CPU_WORDS, GPU_WORDS, search_parts, still_available, to_listing

MAX_WATCHES = 15
MAX_SAVED = 100
MAX_RECHECK = 40          # getItem calls per recheck of saved listings
RESERVE = 1000            # eBay lookups always left for searches: these features stop before going under it
PER_WATCH = 35            # the most lookups one watch can use (its search pages, plus WATCH_LOOKUPS listing details)
WATCH_LOOKUPS = 30
NO_QUOTA_CAP = 600        # the most lookups one check of all watches may use when eBay won't say how many are left
WATCH_RESULTS = 5         # listings looked at per watch (the cheapest decides)
AGAIN_PCT = 3             # the same listing alerts again only after a further drop of this many percent
RECHECK_MINUTES = 60      # saved listings are rechecked at most this often when the tab opens
ITEM_MAX_AGE = 55         # minutes a getItem reply may be reused when rechecking (5 when you press Check again)


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(d: datetime) -> str:
    return d.isoformat(timespec="seconds")


def when(s) -> datetime | None:
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def text(s, n: int = 100) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def query(keyword: str) -> str:
    """The words sent to eBay: no brackets, quotes or symbols, which eBay's search reads as operators."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s.\-]", " ", str(keyword or ""))).strip()


def money(v: float) -> str:
    return f"${v:,.0f}" if float(v).is_integer() else f"${v:,.2f}"


def many(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


class Store:
    """One JSON file holding one list. A damaged file is set aside, never silently overwritten, and the list starts empty."""

    def __init__(self, path: Path, key: str):
        self.path, self.key, self.lock = path, key, threading.RLock()

    def load(self) -> dict:
        try:
            data = json.loads(self.path.read_text())
            if isinstance(data, dict) and isinstance(data.get(self.key), list):
                data[self.key] = [x for x in data[self.key] if isinstance(x, dict)]
                return data
        except FileNotFoundError:
            return {self.key: []}
        except (OSError, ValueError):
            pass
        try:
            self.path.replace(self.path.with_suffix(".damaged"))
        except OSError:
            pass
        return {self.key: []}

    def save(self, data: dict) -> bool:
        try:
            write_private(self.path, json.dumps(data, indent=1))
            return True
        except OSError:
            return False


# ---------------------------------------------------------------- price watches
def _table(cat: str, cfg: dict):
    return (cfg["gpu_table"], GPU_WORDS) if cat == "gpu" else (cfg["cpu_table"], CPU_WORDS) if cat == "cpu" else (None, None)


def new_watch(form, cfg: dict, watches: list[dict], now: datetime | None = None) -> tuple[dict | None, str]:
    """A watch from the form or a part row's Watch button, or (None, what's wrong).
    Watching the same thing again changes its target instead of adding a second watch."""
    if not isinstance(form, dict):
        return None, "That watch couldn't be read."
    kw, cat = text(form.get("keyword")), form.get("category")
    if not query(kw):
        return None, "Type the part to watch, like RX 9070 XT."
    if cat not in CATEGORIES:
        return None, "Pick the kind of part."
    try:
        target = round(float(form.get("target")), 2)
    except (TypeError, ValueError):
        return None, "Enter the most you want to pay."
    if not math.isfinite(target) or not 1 <= target <= 20000:
        return None, "Use a price from $1 to $20,000."
    used = bool(form.get("used"))
    key = form.get("model_key") if isinstance(form.get("model_key"), str) and re.fullmatch(r"[\w.\-]{1,80}", form["model_key"]) else None
    name = text(form.get("model_name"), 80) if key else ""
    table, words = _table(cat, cfg)
    if table:                                 # a graphics card or processor the app knows: watch exactly that model
        found = match_table(kw, table, words)
        if found:
            key, name = found, table[found]["name"]
    if cat == "gpu":
        brand = plan.gpu_brand(name or kw)
        if brand and brand not in plan.gpu_brands(cfg):
            b = plan.BRAND_NAMES[brand]
            return None, f"That's an {b} card, and {b} cards are turned off in Settings."
    same = next((w for w in watches if query(w["keyword"]).lower() == query(kw).lower() and w["category"] == cat and w["used"] == used), None)
    if same:
        same["target"] = target
        return same, ""
    if len(watches) >= MAX_WATCHES:
        return None, f"You can watch up to {MAX_WATCHES} parts. Remove one to add another."
    w = {"id": "w" + secrets.token_hex(5), "keyword": kw, "category": cat, "model_key": key, "model_name": name, "target": target,
         "used": used, "created": iso(now or now_utc()), "checked": "", "best": None, "lead": None, "hit": False, "note": "", "alerts": {}}
    watches.append(w)
    return w, ""


def _norm(s) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(s or "").lower()).strip()


def best_lead(w: dict, leads, now: datetime) -> dict | None:
    """The cheapest current deal post or alert email for the same part. A lead: its price is from the post, not the store."""
    out = None
    for d in leads or []:
        if not isinstance(d, dict) or d.get("category") != w["category"] or not d.get("url"):
            continue
        price = d.get("price")
        if not isinstance(price, (int, float)) or isinstance(price, bool) or not price > 0:
            continue
        ends = when(d.get("expires")) if d.get("expires") else None
        if ends and ends <= now:
            continue
        same = (w.get("model_name") and _norm(d.get("model")) == _norm(w["model_name"])) or keyword_match(w["keyword"], str(d.get("title") or ""))
        if same and (out is None or price < out["price"]):
            out = d
    return out and {k: out.get(k) for k in ("source", "store", "price", "url", "title", "posted", "key")}


def lead_says(lead: dict) -> str:
    """"DealNews says $529 at Newegg." """
    return f"{lead.get('source') or 'A deal site'} says {money(lead['price'])}" + (f" at {lead['store']}" if lead.get("store") else "") + "."


def _again(w: dict, ident: str, price: float) -> bool:
    """True if this hit hasn't been alerted yet: a new listing, or the same one at least AGAIN_PCT percent cheaper than when it was."""
    seen = w.setdefault("alerts", {})
    before = seen.get(ident)
    if isinstance(before, (int, float)) and price > round(before * (1 - AGAIN_PCT / 100), 2):
        return False
    seen.pop(ident, None)
    seen[ident] = price
    while len(seen) > 20:                     # remember the latest 20
        seen.pop(next(iter(seen)))
    return True


def name_of(w: dict) -> str:
    """The short name alerts use: "RX 9070 XT", not "Radeon RX 9070 XT"."""
    return plan.short(w["model_name"]) if w.get("model_name") and w["category"] == "gpu" else w.get("model_name") or w["keyword"]


def short_title(x: dict) -> str:
    """A saved listing's name in an alert: its model if known, else the start of its title."""
    if x.get("model_name"):
        return plan.short(x["model_name"]) if x.get("category") == "gpu" else x["model_name"]
    t = x.get("title") or "listing"
    return t if len(t) <= 40 else t[:40].rsplit(" ", 1)[0] + "…"


def check_watch(api, cfg: dict, w: dict, leads, plain_used=None, now: datetime | None = None, seen: list | None = None) -> dict | None:
    """Look up one watch: the cheapest listing that passes the filters (and the GPU brand setting), and any cheaper lead.
    Updates the watch in place. Returns an alert when it newly hits its target. seen: collects the listings that passed."""
    now = now or now_utc()
    wcfg = dict(cfg, search=dict(cfg["search"], max_detail_lookups=WATCH_LOOKUPS))
    r = search_parts(api, wcfg, query(w["keyword"]), w["category"], plain_used, limit=WATCH_RESULTS, new_only=not w["used"],
                     model_key=w.get("model_key"))
    # only parts the app recognizes (that leaves out laptop memory, for one), and the GPU brands you picked
    found = [l for l in r.listings if l.model_key and not l.auction and l.total > 0 and (w["category"] != "gpu" or plan.brand_ok(l.model_name, cfg))]
    best = min(found, key=lambda l: l.total, default=None)
    if seen is not None:
        seen.extend(found)
    lead = best_lead(w, leads, now)
    if lead and best and lead["price"] >= best.total:
        lead = None                           # eBay is as cheap: no need to send anyone to a deal post
    w["checked"], w["lead"] = iso(now), lead
    w["best"] = best and {"title": best.title, "url": best.url, "item_id": best.item_id, "total": best.total, "price": best.price,
                          "shipping": best.shipping, "condition": best.condition, "condition_id": best.condition_id,
                          "seller": best.seller, "seller_feedback_pct": best.seller_feedback_pct,
                          "seller_feedback_count": best.seller_feedback_count, "model_name": best.model_name}
    w["note"] = "" if best or lead else ("eBay didn't answer for this one. It will be tried again next time." if r.errors
                                         else "Nothing on eBay passes the checks right now.")
    hits = []
    if best and best.total <= w["target"]:
        hits.append(("ebay:" + best.item_id, best.total, f"{money(best.total)} on eBay (target {money(w['target'])})", best.url))
    if lead and lead["price"] <= w["target"]:
        hits.append(("lead:" + str(lead.get("key") or lead["url"]), lead["price"],
                     lead_says(lead)[:-1] + f" (target {money(w['target'])}). A lead: check the store's price.", lead["url"]))
    w["hit"] = bool(hits)
    if not hits:
        return None
    ident, price, body, url = min(hits, key=lambda h: h[1])
    if not _again(w, ident, price):
        return None
    return {"kind": "watch", "key": f"{w['id']}:{ident}", "watch": w["id"], "title": f"{name_of(w)} hit your price", "body": body, "url": url}


def check_watches(api, cfg: dict, watches: list[dict], leads, plain_used=None, left: int | None = None, now: datetime | None = None,
                  progress=lambda done, total, label: None, seen: list | None = None) -> tuple[list[dict], str]:
    """Check every watch. Returns (alerts, note). Stops early so at least RESERVE eBay lookups stay for searches.
    left: lookups left today (None if eBay wouldn't say)."""
    now, alerts = now or now_utc(), []
    room = (left - RESERVE) if left is not None else NO_QUOTA_CAP
    start = api.calls
    for i, w in enumerate(watches):
        if room - (api.calls - start) < PER_WATCH:
            n = len(watches) - i
            why = f"only {left:,} eBay lookups are left today, and {RESERVE:,} are kept for your searches" if left is not None \
                else "the app couldn't tell how many eBay lookups are left today, so it stopped early"
            return alerts, f"{n} watches weren't checked: {why}." if n > 1 else f"1 watch wasn't checked: {why}."
        progress(i, len(watches), f"Checking {name_of(w)}")
        try:
            a = check_watch(api, cfg, w, leads, plain_used, now, seen)
        except (Cancelled, EbayDown):
            raise                             # cancelled, offline, or out of lookups: stop
        except EbayError:
            w["checked"], w["note"] = iso(now), "eBay didn't answer for this one. It will be tried again next time."
            continue
        if a:
            alerts.append(a)
    return alerts, ""


# ---------------------------------------------------------------- saved listings
def saved_entry(e, now: datetime | None = None) -> tuple[dict | None, str]:
    """A snapshot of a row as it was when saved: an eBay listing, or a Store deals lead."""
    if not isinstance(e, dict) or e.get("kind") not in ("ebay", "lead"):
        return None, "That listing couldn't be saved."
    url, title = str(e.get("url") or ""), text(e.get("title"), 220)
    if not link_ok(url) or not title:
        return None, "That listing couldn't be saved."

    def num(k):
        v = e.get(k)
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return round(v, 2) if math.isfinite(v) and 0 <= v < 1e6 else None
    price, ship = num("price"), num("shipping") or 0.0
    out = {"id": "s" + secrets.token_hex(5), "kind": e["kind"], "title": title, "url": url, "price": price, "shipping": ship,
           "model_name": text(e.get("model_name"), 80),
           "category": e.get("category") if e.get("category") in CATEGORIES + ["prebuilt"] else "", "saved_at": iso(now or now_utc()),
           "status": "saved", "checked": ""}
    if e["kind"] == "ebay":
        item = str(e.get("item_id") or "")
        if not re.fullmatch(r"[\w|.\-]{1,80}", item) or price is None:
            return None, "That listing couldn't be saved."
        out.update(key="ebay:" + item, item_id=item, source="eBay", total=round(price + ship, 2), condition=text(e.get("condition"), 60),
                   auction=bool(e.get("auction")), ends=text(e.get("ends"), 40))
        out["saved_total"] = out["now_total"] = out["total"]
    else:
        out.update(key="lead:" + text(e.get("key") or url, 300), source=text(e.get("source"), 40) or "Deal site", store=text(e.get("store"), 40),
                   posted=text(e.get("posted"), 40), total=price, saved_total=price, now_total=price)
    return out, ""


def add_saved(items: list[dict], entry: dict) -> tuple[dict | None, str]:
    old = next((x for x in items if x.get("key") == entry["key"]), None)
    if old:
        return old, ""
    if len(items) >= MAX_SAVED:
        return None, f"You can save up to {MAX_SAVED} listings. Remove some first (Remove ended helps)."
    items.append(entry)
    return entry, ""


def _update(x: dict, d: dict | None, now: datetime) -> list[dict]:
    """Apply a fresh getItem reply (None: gone) to a saved listing. Returns its alerts, each said once."""
    x["checked"], out = iso(now), []
    l = to_listing(d, x.get("category") or "")[0] if d else None
    ends = when(l.ends) if l and l.ends else None
    if d is None or not still_available(d) or (ends and ends <= now):
        x["status"] = "gone"
        if not x.get("told_gone"):
            x["told_gone"] = True
            out.append({"kind": "gone", "key": x["key"] + ":gone", "title": f"Saved: {short_title(x)} has ended or sold", "body": x["title"], "url": x["url"]})
        return out
    if not l:
        return out                            # unreadable reply: keep what it said before
    total = round(l.price + (l.shipping if l.shipping_known else x.get("shipping") or 0), 2)
    x.update(now_total=total, auction=l.auction, ends=l.ends or "")
    if l.auction and ends and ends <= now + timedelta(hours=24):
        x["status"] = "ending"
        if not x.get("told_ending"):
            x["told_ending"] = True
            out.append({"kind": "ending", "key": x["key"] + ":ending", "title": f"Saved: {short_title(x)} auction ends within 24 hours",
                        "body": f"Bid now {money(total)}. {x['title']}", "url": x["url"]})
    else:
        x["status"] = "changed" if abs(total - x["saved_total"]) >= 0.01 else "available"
    was = x.get("told_price", x["saved_total"])
    if total < was - 0.005:
        x["told_price"] = total
        out.append({"kind": "price_drop", "key": f"{x['key']}:{total}", "title": f"Saved: {short_title(x)} dropped {money(round(was - total, 2))} to {money(total)}",
                    "body": x["title"], "url": x["url"]})
    return out


def recheck_saved(api, items: list[dict], left: int | None = None, now: datetime | None = None, max_age: float = ITEM_MAX_AGE) -> tuple[list[dict], str]:
    """Look up saved eBay listings again: at most MAX_RECHECK getItem calls, longest-unchecked first, and never below RESERVE lookups.
    Deal-site leads can't be rechecked (there's no API). Updates the items in place; returns (alerts, note)."""
    now = now or now_utc()
    todo = sorted((x for x in items if x.get("kind") == "ebay" and x.get("status") != "gone"), key=lambda x: x.get("checked") or "")
    room = MAX_RECHECK if left is None else min(MAX_RECHECK, left - RESERVE)
    if todo and room <= 0:
        return [], f"Saved listings weren't rechecked: only {left:,} eBay lookups are left today, and {RESERVE:,} are kept for your searches."
    alerts = []
    for x in todo[:room]:
        try:
            d = api.item(x["item_id"], max_age)
        except EbayGone:
            d = None
        except EbayDown:
            return alerts, "eBay couldn't be reached, so some saved listings weren't rechecked."
        except EbayError:
            continue
        alerts += _update(x, d, now)
    left_over = len(todo) - max(room, 0)
    return alerts, f"{many(left_over, 'more listing')} will be rechecked next time." if left_over > 0 else ""
