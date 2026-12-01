"""Official eBay APIs only: OAuth, Taxonomy, Browse search and getItem. Safe to share between threads."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import requests

BASE = "https://api.ebay.com"
SCOPE = "https://api.ebay.com/oauth/api_scope"
OFFLINE = "Can't reach eBay. Check your internet connection and try again."

# Taxonomy query + pattern the suggested category name must match.
CATEGORY_LOOKUP = {
    "prebuilt": ("Desktops & All-In-One Computers", r"desktops.*all.?in.?one"),
    "gpu": ("graphics card", r"graphics.*card"),
    "cpu": ("computer processor", r"cpus?.*processor"),
    "motherboard": ("computer motherboard", r"^motherboards?$"),
    "ram": ("desktop memory RAM", r"memory.*ram"),
    "ssd": ("solid state drive", r"solid state drive"),
    "psu": ("computer power supply", r"^power suppl"),
    "case": ("computer case", r"^computer cases"),
    "cooler": ("CPU cooler", r"cpu.*(fan|heat|cool)"),
}


class EbayError(Exception):
    pass


class EbayDown(EbayError):
    """eBay can't be reached at all: stop instead of retrying every search."""


class EbayLimit(EbayDown):
    """The day's allowance of eBay calls is used up."""


class EbayGone(EbayError):
    """The listing has ended, sold or been taken down."""


class Cancelled(Exception):
    pass


def write_private(path: Path, text: str):
    """Write a file only this account can read, without ever leaving a half-written one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")      # mkstemp files are 0600
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ResponseCache:
    """Recent eBay replies on disk, so checking again soon costs few calls. Optional: any problem just means no cache."""

    def __init__(self, path: Path):
        self.lock, self.db = threading.Lock(), None
        for attempt in range(2):
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                self.db = sqlite3.connect(path, check_same_thread=False)
                os.chmod(path, 0o600)
                self.db.execute("CREATE TABLE IF NOT EXISTS r (k TEXT PRIMARY KEY, t REAL, body TEXT)")
                self.db.execute("DELETE FROM r WHERE t < ?", (time.time() - 6 * 3600,))
                self.db.commit()
                return
            except (sqlite3.Error, OSError):
                self.db = None
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    return

    def get(self, key: str, max_age: float) -> dict | None:
        if self.db is None or max_age <= 0:
            return None
        try:
            with self.lock:
                row = self.db.execute("SELECT t, body FROM r WHERE k=?", (key,)).fetchone()
            return json.loads(row[1]) if row and 0 <= time.time() - row[0] < max_age else None
        except (sqlite3.Error, ValueError):
            return None

    def put(self, key: str, value: dict):
        if self.db is None:
            return
        try:
            with self.lock:
                self.db.execute("REPLACE INTO r VALUES (?,?,?)", (key, time.time(), json.dumps(value)))
                self.db.commit()
        except sqlite3.Error:
            pass


class EbayClient:
    def __init__(self, cfg: dict, root: Path, session=None, keys: tuple[str, str] | None = None, save_token: bool = True):
        self.cfg, self.cache = cfg, root / "cache"
        self._session, self._local = session, threading.local()
        self._keys, self._save_token = keys, save_token
        self._lock, self._cat_lock = threading.RLock(), threading.Lock()
        self._token: dict | None = None
        self._groups: dict[str, dict] = {}
        self._items: dict[str, dict] = {}
        self._fails = 0
        self._limit: EbayLimit | None = None
        self.calls = 0
        self.store = ResponseCache(self.cache / "responses.sqlite") if save_token else None
        self.stop = threading.Event()         # set to cancel

    @property
    def s(self):
        if self._session is not None:
            return self._session
        if not hasattr(self._local, "s"):
            self._local.s = requests.Session()
        return self._local.s

    def cancelled(self) -> bool:
        return self.stop.is_set()

    def _wait(self, seconds: float):
        if self.stop.wait(seconds):
            raise Cancelled

    # -- OAuth ---------------------------------------------------------
    def keys(self) -> tuple[str, str]:
        cid, secret = self._keys or (os.environ.get("EBAY_CLIENT_ID", "").strip(), os.environ.get("EBAY_CLIENT_SECRET", "").strip())
        if not cid or not secret:
            raise EbayError("No eBay keys yet: EBAY_CLIENT_ID and EBAY_CLIENT_SECRET are needed.")
        return cid, secret

    def token(self, force: bool = False, stale: str | None = None) -> str:
        with self._lock:
            cid, secret = self.keys()
            path = self.cache / "ebay_token.json"
            owner = hashlib.sha256(f"{cid}:{secret}".encode()).hexdigest()[:16]     # new keys -> new token
            if self._token is None and not force:
                try:
                    t = json.loads(path.read_text())
                    if isinstance(t, dict) and isinstance(t.get("token"), str) and isinstance(t.get("expires"), (int, float)):
                        self._token = t
                except (OSError, ValueError):
                    pass
            t = self._token
            if t and t.get("owner") == owner and time.time() < t["expires"] - 120 and t["token"] != stale and (not force or stale):
                return t["token"]
            try:
                r = self.s.post(f"{BASE}/identity/v1/oauth2/token", auth=(cid, secret), timeout=20,
                                data={"grant_type": "client_credentials", "scope": SCOPE})
            except requests.RequestException as e:
                raise EbayDown(OFFLINE) from e
            if r.status_code != 200:
                if "invalid_client" in r.text:
                    raise EbayError("eBay didn't accept the keys. Use the Production App ID and Cert ID, and check that the keyset is enabled "
                                    "(Application Keys > Notifications > Marketplace Account Deletion: subscribe or opt out).")
                raise EbayError(f"eBay sign-in failed (HTTP {r.status_code}). Try again in a few minutes.")
            try:
                j = r.json()
                self._token = {"token": j["access_token"], "expires": time.time() + int(j["expires_in"]), "owner": owner}
            except (ValueError, KeyError, TypeError) as e:
                raise EbayError("eBay sent an unexpected sign-in reply. Try again in a few minutes.") from e
            if self._save_token:
                try:
                    write_private(path, json.dumps(self._token))
                except OSError:
                    pass                      # caching is optional
            return self._token["token"]

    def quota(self) -> dict | None:
        """Calls left today: {'limit', 'left', 'resets'} or None. Doesn't count against the allowance."""
        try:
            r = self.s.get(f"{BASE}/developer/analytics/v1_beta/rate_limit/", params={"api_context": "buy", "api_name": "browse"}, timeout=15,
                           headers={"Authorization": f"Bearer {self.token()}"})
            for x in r.json().get("rateLimits") or []:
                for q in x.get("resources") or []:
                    if q.get("name") == "buy.browse":
                        z = q["rates"][0]
                        t = datetime.fromisoformat(z["reset"].replace("Z", "+00:00")).astimezone()
                        return {"limit": int(z["limit"]), "left": int(z["remaining"]), "resets": f"{t:%b %d at %I:%M %p}".replace(" 0", " ")}
        except (requests.RequestException, ValueError, KeyError, TypeError, IndexError, AttributeError, EbayError):
            pass
        return None

    def cached(self, path: str, params: dict | None, minutes: float) -> dict:
        key = json.dumps([path, params, self.cfg["location"]["zip"]], sort_keys=True)
        hit = self.store.get(key, minutes * 60) if self.store else None
        if hit is None:
            hit = self.get(path, params)
            if self.store:
                self.store.put(key, hit)
        return hit

    def get(self, path: str, params: dict | None = None) -> dict:
        refreshed, why = False, "no reply"
        for attempt in range(4):
            if self.stop.is_set():
                raise Cancelled
            if self._limit:
                raise self._limit
            if self._fails >= 4:
                raise EbayDown(OFFLINE)
            tok = self.token()
            try:
                self.calls += 1
                r = self.s.get(BASE + path, params=params, timeout=20, headers={
                    "Authorization": f"Bearer {tok}", "X-EBAY-C-MARKETPLACE-ID": "EBAY_US",
                    "X-EBAY-C-ENDUSERCTX": f"contextualLocation=country%3DUS%2Czip%3D{self.cfg['location']['zip']}"})
            except requests.RequestException as e:
                self._fails += 1
                why = "network error"
                if attempt >= 2:
                    raise EbayDown(OFFLINE) from e
                self._wait(0.5 * 2 ** attempt)
                continue
            if r.status_code == 200:
                try:
                    j = r.json()
                except ValueError:
                    j = None
                if isinstance(j, dict):
                    self._fails = 0
                    return j
                why = "unreadable reply"
            elif r.status_code == 401 and not refreshed:
                refreshed = True
                self.token(force=True, stale=tok)
                continue
            elif r.status_code == 429:
                with self._lock:
                    if not self._limit:
                        q = self.quota()
                        if q and q["left"] <= 0:
                            self._limit = EbayLimit(f"Today's {q['limit']:,} eBay lookups are used up. They reset {q['resets']}.")
                if self._limit:
                    raise self._limit
                why = "eBay asked us to slow down"
            elif r.status_code >= 500:
                why = f"eBay error {r.status_code}"
            elif r.status_code in (404, 410):
                raise EbayGone(f"eBay has no such listing now (HTTP {r.status_code})")
            else:
                raise EbayError(f"eBay refused the request (HTTP {r.status_code})")
            if attempt < 3:
                try:
                    ra = float(getattr(r, "headers", {}).get("Retry-After", 0))
                except (TypeError, ValueError):
                    ra = 0
                self._wait(min(max(0.5 * 2 ** attempt, ra), 10))
        raise EbayError(why)

    # -- Taxonomy (cached 30 days) -------------------------------------
    def category_id(self, name: str) -> str:
        path = self.cache / "ebay_categories.json"
        with self._cat_lock:
            try:
                saved = json.loads(path.read_text())
                if not isinstance(saved, dict):
                    saved = {}
            except (OSError, ValueError):
                saved = {}
            hit = saved.get(name)
            if isinstance(hit, dict) and hit.get("id") and time.time() - hit.get("at", 0) < 30 * 86400:
                return hit["id"]
            tree = self.get("/commerce/taxonomy/v1/get_default_category_tree_id", {"marketplace_id": "EBAY_US"})
            query, pat = CATEGORY_LOOKUP[name]
            sug = self.get(f"/commerce/taxonomy/v1/category_tree/{tree.get('categoryTreeId', '0')}/get_category_suggestions",
                           {"q": query}).get("categorySuggestions") or []
            cands = [(c["category"]["categoryId"], c["category"]["categoryName"]) for c in sug]
            found = next((c for c in cands if re.search(pat, c[1], re.I)), None)
            if not found:
                raise EbayError(f"eBay has no category matching '{query}'")
            saved[name] = {"id": found[0], "name": found[1], "at": time.time()}
            try:
                write_private(path, json.dumps(saved, indent=1))
            except OSError:
                pass
            return found[0]

    # -- Browse --------------------------------------------------------
    def search(self, keyword: str, category: str, condition_ids: list[str], price: tuple[int, int],
               auctions: bool = False, pages: int = 2):
        """Yield item summaries, lowest price + shipping first."""
        buying = "FIXED_PRICE|AUCTION" if auctions else "FIXED_PRICE"
        params = {"q": keyword, "category_ids": self.category_id(category), "limit": 200, "sort": "price",
                  "filter": f"buyingOptions:{{{buying}}},deliveryCountry:US,itemLocationCountry:US,"
                            f"conditionIds:{{{'|'.join(condition_ids)}}},"
                            f"price:[{price[0]}..{price[1]}],priceCurrency:USD"}
        for page in range(pages):
            d = self.cached("/buy/browse/v1/item_summary/search", dict(params, offset=page * 200), 10)
            yield from d.get("itemSummaries") or []
            if not d.get("next"):
                return

    def group(self, group_id: str) -> dict:
        """Every option of a configurable listing (remembered for this run)."""
        if group_id not in self._groups:
            self._groups[group_id] = self.cached("/buy/browse/v1/item/get_items_by_item_group", {"item_group_id": group_id}, 60)
        return self._groups[group_id]

    def item(self, item_id: str, minutes: float = 180) -> dict:
        """getItem. A reply up to `minutes` old is reused (saved listings are rechecked with a shorter age)."""
        if item_id not in self._items:
            self._items[item_id] = self.cached(f"/buy/browse/v1/item/{requests.utils.quote(item_id, safe='')}", None, minutes)
        return self._items[item_id]
