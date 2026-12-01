"""Deal leads from outside eBay: official deal-site RSS feeds and price-alert emails.

A lead is never used in a build. Its price comes from a deal post or an alert email, not from the
store's own listing, so every lead says where it came from and when. Feeds are read only when the
site's robots.txt allows it, with a pause of a few seconds between requests to the same site. The
alert inbox is opened read-only: nothing is marked read, moved or deleted."""
from __future__ import annotations

import email
import email.policy
import html
import imaplib
import os
import re
import ssl
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit

import requests

from . import plan
from .catalog import accessory, identify, match_table
from .search import GPU_WORDS, guess_category

AGENT = "PCDealHunter"
UA = f"{AGENT}/2.0 (personal price tracker)"
DN = "{https://www.dealnews.com/ns/rss/1.0.htm}"
ATOM = "{http://www.w3.org/2005/Atom}"
ORDER = ["gpu", "cpu", "motherboard", "ram", "ssd", "psu", "case", "cooler", "prebuilt", "sale"]
LABEL = {"gpu": "Graphics cards", "cpu": "Processors", "motherboard": "Motherboards", "ram": "RAM", "ssd": "Storage",
         "psu": "Power supplies", "case": "Cases", "cooler": "CPU coolers", "prebuilt": "Prebuilt PCs", "sale": "Sales and roundups"}
# The only sites the app opens links to: https, on the site itself or a subdomain of it.
LINK_HOSTS = ("ebay.com", "dealnews.com", "tomshardware.com", "pcpartpicker.com", "slickdeals.net", "camelcamelcamel.com", "keepa.com",
              "bestbuy.com", "newegg.com", "amazon.com", "walmart.com", "bhphotovideo.com", "microcenter.com", "adorama.com",
              "antonline.com", "dell.com", "hp.com", "lenovo.com", "costco.com", "samsclub.com", "target.com", "woot.com",
              "corsair.com", "nzxt.com", "msi.com", "asus.com", "gigabyte.com")
RETAILER_NAMES = {"B&H Photo Video": "B&H", "Woot! An Amazon Company": "Woot", "Dell Technologies": "Dell",
                  "Dell Refurbished Store": "Dell Refurbished"}
# Store names. The first group also names products ("Amazon Basics", "Dell XPS"), so they only count after "at", "@", "from"...
_CONTEXT_ONLY = [("Amazon", r"amazon(?!\s+basics)"), ("Dell", r"dell"), ("Lenovo", r"lenovo"), ("eBay", r"ebay"), ("HP", r"hp"),
                 ("Target", r"target"), ("AliExpress", r"aliexpress")]
_PLAIN = [("Best Buy", r"best\s?buy"), ("Newegg", r"newegg"), ("Micro Center", r"micro\s?center"), ("B&H", r"b\s?&\s?h(?:\s+photo)?|bhphoto\w*"),
          ("Walmart", r"walmart"), ("Adorama", r"adorama"), ("Antonline", r"antonline"), ("Woot", r"woot"), ("Costco", r"costco"),
          ("Sam's Club", r"sam'?s\s?club")]
_AT = r"(?:\bat|@|\bfrom|\bvia|\bon|\bsold by|\bships from|\()\s*(?:the\s+)?"

_PRICE = re.compile(r"\$\s?(\d{1,3}(?:,\d{3})+|\d+)(\.\d{2})?(?![\d,])")
_NOT_BEFORE = re.compile(r"(?:\bsave|\bsaving|savings of|\boff|up to|\bextra|\bover|\bunder|\bbelow|less than|\bfrom|starting at|\bwas|\blist(?: price)?|"
                         r"\breg\.?|regular(?: price)?|\bmsrp|originally|alert price(?: of)?|target(?: price)?(?: of)?|your price(?: of)?|\bbudget(?: of)?|"
                         r"\bcredit|rebate|gift card|\bvs\.?|\bor|\bthan|threshold(?: of)?|\bbelow|\bby|\bcut|\bslashed)\s*:?\s*$", re.I)
_NOT_AFTER = re.compile(r"\s*(?:off|discount|savings?|credit|gift|rebate|back|cash|instant|less|cheaper|lower|price drop|drop|in savings|value|reward|promo"
                        r"|or less|or lower|and under|threshold)\b", re.I)
_TAIL = re.compile(r"\s+(?:for|is|at|now|only|just|drops to|down to)\s+(?:only\s+|just\s+|from\s+)?\$[\d,]+(?:\.\d\d)?\b.*$"
                   r"|\s+[-–]\s+\$[\d,]+(?:\.\d\d)?.*$|\s*\$[\d,]+(?:\.\d\d)?\s*(?:at|@)\s+.*$", re.I)
_SYSTEM = re.compile(r"\b(gaming (?:desktop|pc|computer|tower|rig)s?|desktop (?:pc|computer|tower)s?|prebuilt|pre-built|tower pc|desktops)\b"
                     r"|\bdesktop\b(?!\s+(?:processor|cpu|memory|ram|motherboard|board|kit|ddr\d|edition|graphics|gpu|video))", re.I)
_LAPTOP = re.compile(r"\b(laptop|notebook|chromebook|macbook|handheld|tablet|ipad|mini pc|all-in-one|aio pc|imac|mac mini|steam deck|rog ally|legion go)\b", re.I)
_SALE = re.compile(r"\b(sales?|deals|event|clearance|savings|roundup|bundles?)\b|%\s*off|\bup to \d+%", re.I)
_PC = re.compile(r"\b(pc|gaming|graphics cards?|gpus?|video cards?|ssds?|nvme|ram|ddr5|memory|motherboards?|processors?|cpus?|power suppl(?:y|ies)|psus?|"
                 r"components?|pc parts|desktops?|gigabyte|msi|asus|asrock|corsair|nzxt|lian li|g\.?skill|crucial|wd_black|amd|nvidia|intel|radeon|geforce)\b", re.I)
_NOT_BUILD = re.compile(r"\b(accessor(?:y|ies)|headsets?|headphones?|keyboards?|mice|mouse|controllers?|monitors?|laptops?|tvs?|chairs?|desks?|routers?|"
                        r"printers?|tablets?|phones?|webcams?|speakers?|software|games?|gift cards?)\b", re.I)
_ACCOUNT = re.compile(r"\b(verify|verification|confirm your|password|sign[\s-]?in|log[\s-]?in|welcome|order|receipt|shipped|shipping confirmation|"
                      r"invoice|your account|security|unsubscribed|survey|newsletter preferences)\b", re.I)
_JUNK_LINK = re.compile(r"unsubscribe|preferences|privacy|settings|manage|help|support|terms|view (?:it )?in (?:your )?browser|logo|facebook|twitter|"
                        r"instagram|youtube|tiktok|app store|google play", re.I)


@dataclass
class Lead:
    source: str                  # "DealNews", "PCPartPicker alert"...
    title: str
    url: str
    store: str = ""              # the retailer, when known
    price: float | None = None   # None when the post has no single price (a sale, "$100 off"...)
    posted: str = ""             # ISO time of the post or email
    expires: str = ""
    category: str = ""           # a part category, "prebuilt" or "sale"
    model: str = ""              # the model it matched, when known
    perf: int | None = None      # graphics cards and prebuilts: speed from gpu_table
    vram_gb: int | None = None
    key: str = ""                # for removing duplicates


@dataclass
class InboxLogin:
    host: str
    user: str
    password: str
    port: int = 993


class InboxError(Exception):
    """A problem with the alert inbox, worded for the person using the app."""


# ---------------------------------------------------------------- text helpers

def link_ok(url) -> bool:
    try:
        u = urlsplit(str(url))
        host = (u.hostname or "").lower()
    except ValueError:
        return False
    return u.scheme == "https" and any(host == h or host.endswith("." + h) for h in LINK_HOSTS)


def _squash(s) -> str:
    return re.sub(r"\s+", " ", html.unescape(str(s or ""))).strip()


def clean_title(title: str) -> str:
    """The product part of a deal title, without "for $329 + free shipping"."""
    t = _squash(title)
    return _TAIL.sub("", t).strip(" -–:|,") or t


def price_in(text: str) -> float | None:
    """The deal price in a line of text. Skips "$100 off", "save $50", "was $199", "your alert price: $300"..."""
    text = text or ""
    for m in _PRICE.finditer(text):
        before, after = text[max(0, m.start() - 26):m.start()], text[m.end():m.end() + 18]
        if _NOT_BEFORE.search(before) or _NOT_AFTER.match(after):
            continue
        v = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        if 1 <= v <= 20000:
            return v
    return None


def store_in(text: str) -> str:
    text = text or ""
    best = None
    for name, rx in _PLAIN + _CONTEXT_ONLY:
        m = re.search(_AT + rf"({rx})\b", text, re.I)
        if m and (best is None or m.start(1) < best[0]):
            best = (m.start(1), name)
    if best:
        return best[1]
    for name, rx in _PLAIN:
        if re.search(rf"\b(?:{rx})\b", text, re.I):
            return name
    return ""


def _retailer(name: str | None) -> str:
    name = _squash(name)
    return RETAILER_NAMES.get(name, name)


def _date(s) -> datetime | None:
    s = (s or "").strip()
    if not s:
        return None
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError, IndexError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _iso(d: datetime | None) -> str:
    return d.astimezone(timezone.utc).isoformat(timespec="seconds") if d else ""


class _Text(HTMLParser):
    """HTML to plain lines, plus each link with its text."""
    BLOCK = {"br", "p", "div", "tr", "li", "td", "th", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "article", "header", "footer"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.links, self._a, self._skip = [], [], None, 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self._skip += 1
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag == "a":
            self._a = [dict(attrs).get("href") or "", []]

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self._skip = max(0, self._skip - 1)
        if tag in self.BLOCK:
            self.out.append("\n")
        if tag == "a" and self._a:
            self.links.append((_squash("".join(self._a[1])), self._a[0].strip()))
            self._a = None

    def handle_data(self, data):
        if self._skip:
            return
        self.out.append(data)
        if self._a:
            self._a[1].append(data)


def html_text(markup: str) -> tuple[str, list[tuple[str, str]]]:
    p = _Text()
    try:
        p.feed(markup or "")
        p.close()
    except Exception:  # noqa: BLE001 - a broken email shouldn't stop the others
        pass
    lines = [_squash(x) for x in "".join(p.out).split("\n")]
    return "\n".join(x for x in lines if x), p.links


# ---------------------------------------------------------------- is it for this build?

def classify(title: str, cfg: dict, system: bool = False):
    """(category, model name, info) when a deal fits the build target, else None.
    system=True: the source says it's a whole PC (a gaming-PC page), whatever the title says."""
    t = clean_title(title)
    req, table = cfg["requirements"], cfg["gpu_table"]
    if (system or _SYSTEM.search(t)) and not re.search(r"\b(graphics card|video card|processor|motherboard|power supply|cpu cooler|memory kit)\b", t, re.I):
        if _LAPTOP.search(t):
            return None
        key = match_table(t, table, GPU_WORDS)
        if key:
            spec = table[key]
            if spec.get("older") or spec["vram_gb"] < req["min_gpu_vram_gb"] or spec["perf"] < req["min_gpu_relative_perf"] or not plan.brand_ok(spec["name"], cfg):
                return None
            ram = re.search(r"\b(\d{1,3})\s*gb\s*(?:ddr\d\s*)?(?:ram|memory)\b", t, re.I)
            if ram and int(ram.group(1)) < req["ram_min_gb"]:
                return None
            return "prebuilt", spec["name"], {"perf": spec["perf"], "vram_gb": spec["vram_gb"]}
        return ("sale", "", {}) if _SALE.search(t) and not _NOT_BUILD.search(t) else None
    cat = guess_category(t, cfg)
    sale = bool(_SALE.search(t) and _PC.search(t) and not _NOT_BUILD.search(t))
    if not cat:
        return ("sale", "", {}) if sale else None
    if accessory(cat, t):
        return None
    got = identify(cat, t, cfg)
    if not got:
        return ("sale", "", {}) if sale else None
    key, name, s = got
    if cat == "gpu" and (s.get("older") or s["vram_gb"] < req["min_gpu_vram_gb"] or s["perf"] < req["min_gpu_relative_perf"] or not plan.brand_ok(name, cfg)):
        return None
    if cat == "cpu" and s.get("socket") not in req["allowed_sockets"]:
        return None
    if cat == "motherboard" and s.get("socket") not in req["allowed_sockets"]:
        return None
    if cat == "ram" and s.get("total_gb", 0) < req["ram_min_gb"]:
        return None
    if cat == "ssd" and (s.get("capacity_tb", 0) < req["ssd_min_tb"] or s.get("pcie_gen", 0) < req["ssd_min_pcie_gen"]):
        return None
    if cat == "psu" and s.get("watts", 0) < req["psu_min_watts"]:
        return None
    info = {"perf": s["perf"], "vram_gb": s["vram_gb"]} if cat == "gpu" else {}
    return cat, _squash(name.replace("80+ Unrated ", "")), info


def _lead(source, title, url, cfg, *, price=None, store="", posted=None, expires=None, key="", category=None, system=False) -> Lead | None:
    got = category or classify(title, cfg, system)
    if not got:
        return None
    cat, model, info = got
    return Lead(source=source, title=_squash(title)[:220], url=url if link_ok(url) else "", store=store,
                price=None if cat == "sale" else price, posted=_iso(posted), expires=_iso(expires), category=cat,
                model=model, perf=info.get("perf"), vram_gb=info.get("vram_gb"), key=key)


# ---------------------------------------------------------------- RSS feeds

def parse_robots(text: str, agent: str = AGENT) -> tuple[list[tuple[bool, str]], float]:
    """Rules and crawl delay for this agent (RFC 9309: its own group if it has one, else the * groups)."""
    groups, agents, rules, delay, open_group = [], [], [], 0.0, False
    for raw in (text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        k, v = (x.strip() for x in line.split(":", 1))
        k = k.lower()
        if k == "user-agent":
            if not open_group and (agents or rules):
                groups.append((agents, rules, delay))
                agents, rules, delay = [], [], 0.0
            agents.append(v.lower())
            open_group = True
            continue
        open_group = False
        if k in ("allow", "disallow"):
            rules.append((k == "allow", v))
        elif k == "crawl-delay":
            try:
                delay = float(v)
            except ValueError:
                pass
    if agents or rules:
        groups.append((agents, rules, delay))
    me = agent.lower()
    mine = [g for g in groups if any(a != "*" and a in me for a in g[0])] or [g for g in groups if "*" in g[0]]
    return [r for g in mine for r in g[1]], max((g[2] for g in mine), default=0.0)


def robots_allows(rules, url: str) -> bool:
    u = urlsplit(url)
    path = (u.path or "/") + (f"?{u.query}" if u.query else "")
    best = None
    for allow, pat in rules:
        if not pat:
            continue
        end = pat.endswith("$")
        rx = "^" + ".*".join(re.escape(p) for p in (pat[:-1] if end else pat).split("*")) + ("$" if end else "")
        if re.match(rx, path) and (best is None or len(pat) > best[0] or (len(pat) == best[0] and allow)):
            best = (len(pat), allow)
    return True if best is None else best[1]


def parse_feed(body: bytes, name: str, cfg: dict, now: datetime) -> tuple[list[Lead], Counter]:
    root = ET.fromstring(body)
    items = root.findall(".//item") or root.findall(f".//{ATOM}entry")
    source = name.split(":", 1)[0].strip()
    max_age = timedelta(days=(cfg.get("leads") or {}).get("max_age_days", 21))
    out, why = [], Counter()
    for it in items:
        title = _squash(it.findtext("title") or it.findtext(f"{ATOM}title"))
        link = (it.findtext("link") or "").strip()
        if not link and it.find(f"{ATOM}link") is not None:
            link = it.find(f"{ATOM}link").get("href", "")
        posted = _date(it.findtext("pubDate") or it.findtext(f"{ATOM}updated") or it.findtext(f"{ATOM}published"))
        if posted and now - posted > max_age:
            why["older than the age limit"] += 1
            continue
        expires = _date(it.findtext(f"{DN}expires"))
        if expires and expires < now:
            why["expired"] += 1
            continue
        desc, _ = html_text(it.findtext("description") or it.findtext(f"{ATOM}summary") or "")
        p = (it.findtext(f"{DN}price") or "").strip()
        try:
            price = float(p) if p else price_in(title)     # never from article text: it mixes prices, discounts and old prices
        except ValueError:
            price = price_in(title)
        store = _retailer(it.findtext(f"{DN}retailer")) or store_in(title) or store_in(desc[:400])
        guid = (it.findtext("guid") or link).split("?", 1)[0]
        system = bool(re.search(r"/(?:desktops?|gaming-pcs?|prebuilts?)(?:/|$)|gaming-pc", urlsplit(link).path, re.I))
        lead = _lead(source, title, link, cfg, price=price, store=store, posted=posted, expires=expires, key=guid, system=system)
        if lead:
            out.append(lead)
        else:
            why["not for this build"] += 1
    return out, why


def fetch_feeds(cfg: dict, session=None, now: datetime | None = None, sleep=time.sleep, clock=time.monotonic):
    """Leads from the feeds in config.yaml, and how each feed went."""
    lc = cfg.get("leads") or {}
    s = session or requests.Session()
    now = now or datetime.now(timezone.utc)
    headers = {"User-Agent": UA, "Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, */*;q=0.5"}
    robots, last, leads, sources = {}, {}, [], []

    def get(host, url, gap):
        wait = gap - (clock() - last.get(host, float("-inf")))
        if wait > 0:
            sleep(wait)
        try:
            return s.get(url, headers=headers, timeout=20)
        finally:
            last[host] = clock()

    for f in lc.get("feeds") or []:
        if f.get("enabled") is False:
            continue
        st = {"name": f["name"], "kind": "feed", "ok": False, "count": 0, "error": ""}
        sources.append(st)
        u = urlsplit(f["url"])
        if u.scheme != "https" or not u.hostname:
            st["error"] = "Only https feeds are read."
            continue
        host, gap = u.netloc.lower(), float(lc.get("delay_seconds", 2.5))
        try:
            if host not in robots:
                r = get(host, f"https://{host}/robots.txt", 0)
                text = r.text if r.status_code < 400 else ("User-agent: *\nDisallow: /" if r.status_code in (401, 403) else "")
                robots[host] = parse_robots(text)
            rules, delay = robots[host]
            if not robots_allows(rules, f["url"]):
                st["error"] = "The site's robots.txt doesn't allow reading this feed, so it was skipped."
                continue
            r = get(host, f["url"], max(gap, delay))
            if r.status_code != 200:
                st["error"] = f"The site answered with error {r.status_code}."
                continue
            got, why = parse_feed(r.content, f["name"], cfg, now)
        except requests.RequestException:
            st["error"] = "Couldn't reach the site."
            continue
        except ET.ParseError:
            st["error"] = "The feed couldn't be read."
            continue
        st.update(ok=True, count=len(got), skipped=dict(why))
        leads += got
    return leads, sources


# ---------------------------------------------------------------- price-alert emails

_HOSTS = {"gmail.com": "imap.gmail.com", "googlemail.com": "imap.gmail.com", "icloud.com": "imap.mail.me.com", "me.com": "imap.mail.me.com",
          "mac.com": "imap.mail.me.com", "yahoo.com": "imap.mail.yahoo.com"}
_NO_PASSWORDS = ("outlook.com", "hotmail.com", "live.com", "msn.com")


def inbox_login(user: str, password: str, host: str = "") -> InboxLogin:
    user, password, host = str(user or "").strip(), re.sub(r"\s+", "", str(password or "")), str(host or "").strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", user, re.I):
        raise InboxError("Enter the full email address of the alert inbox.")
    if not password:
        raise InboxError("Enter the app password for that address.")
    domain = user.rsplit("@", 1)[1].lower()
    if not host and domain in _NO_PASSWORDS:
        raise InboxError("Outlook.com mailboxes need a Microsoft sign-in this app can't do. Use a Gmail or iCloud address for alerts.")
    host = host or _HOSTS.get(domain, "")
    if not host:
        raise InboxError("Enter the mail server (IMAP) for that address, like imap.gmail.com.")
    if not re.fullmatch(r"[a-z0-9]([a-z0-9\-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9\-]*[a-z0-9])?)+", host):
        raise InboxError("That mail server name doesn't look right. It's usually like imap.gmail.com.")
    return InboxLogin(host, user, password)


def inbox_from_env(env=None) -> InboxLogin | None:
    env = os.environ if env is None else env
    if not env.get("ALERTS_IMAP_USER", "").strip() or not env.get("ALERTS_IMAP_PASSWORD", "").strip():
        return None
    return inbox_login(env["ALERTS_IMAP_USER"], env["ALERTS_IMAP_PASSWORD"], env.get("ALERTS_IMAP_HOST", ""))


def _connect(host: str, port: int):
    try:                                   # the packaged app can't always find the system's certificates; requests' own bundle always ships
        import certifi
        ctx = ssl.create_default_context(cafile=certifi.where())
    except (ImportError, OSError):
        ctx = ssl.create_default_context()
    return imaplib.IMAP4_SSL(host, port, ssl_context=ctx, timeout=20)


def _open(login: InboxLogin, connect):
    try:
        box = connect(login.host, login.port)
    except (OSError, imaplib.IMAP4.error) as e:
        raise InboxError(f"Couldn't reach the mail server {login.host}.") from e
    try:
        box.login(login.user, login.password)
    except imaplib.IMAP4.error as e:
        _close(box)
        raise InboxError("The mail server didn't accept that address and app password. Gmail and iCloud need an app password, "
                         "not your normal password.") from e
    return box


def _close(box):
    try:
        box.logout()
    except Exception:  # noqa: BLE001
        pass


def check_inbox_login(login: InboxLogin, connect=_connect) -> None:
    _close(_open(login, connect))


def _body(msg) -> tuple[str, list[tuple[str, str]]]:
    plain, rich = msg.get_body(preferencelist=("plain",)), msg.get_body(preferencelist=("html",))
    text, links = "", []
    if rich is not None:
        try:
            text, links = html_text(rich.get_content())
        except (LookupError, ValueError):
            pass
    if plain is not None:
        try:
            text = plain.get_content()
        except (LookupError, ValueError):
            pass
    links += [("", u.rstrip(".,)")) for u in re.findall(r"https://[^\s<>\"')\]]+", text)]
    return text, links


def _link_for(links, title, line) -> str:
    t, ln = title.lower(), line.lower()
    for text, href in links:
        x = text.lower()
        if link_ok(href) and x and len(x) > 6 and (x in t or x in ln or t[:40] in x):
            return href
    return ""


def _rest(line: str) -> int:
    """How much of a priced line is left without the price, store and filler words."""
    t = _PRICE.sub(" ", line)
    for _, rx in _PLAIN + _CONTEXT_ONLY:
        t = re.sub(rf"\b(?:{rx})\b", " ", t, flags=re.I)
    return len(_squash(re.sub(r"\b(now|only|just|price|is|at|for|new|sale|deal|dropped|drops|to)\b|[@:\-–|()!.,]", " ", t, flags=re.I)))


def parse_alert(msg, cfg: dict, senders: dict[str, str]) -> list[Lead] | None:
    """Leads in one alert email. None means it isn't an alert this app reads (an account email, an unknown sender)."""
    addr = parseaddr(str(msg.get("From", "")))[1].lower()
    domain = addr.rsplit("@", 1)[-1]
    source = next((n for d, n in senders.items() if domain == d or domain.endswith("." + d)), None)
    subject = _squash(msg.get("Subject", ""))
    if not source or _ACCOUNT.search(subject):
        return None
    posted = _date(msg.get("Date"))
    text, links = _body(msg)
    fallback = next((h for x, h in links if link_ok(h) and not _JUNK_LINK.search(x + " " + h) and urlsplit(h).path not in ("", "/")), "")
    own_store = source if source in {n for n, _ in _PLAIN + _CONTEXT_ONLY} else ""
    out, seen, product, pending = [], set(), "", None
    for line in [_squash(x) for x in text.splitlines()][:500]:
        if not line:
            continue
        urls = re.findall(r"https://[^\s<>\"')\]]+", line)
        if urls and len(line) - len(urls[0]) < 8:          # a line that's just a link belongs to the deal above it
            u = urls[0].rstrip(".,)")
            if pending is not None and link_ok(u) and not _JUNK_LINK.search(u):
                pending.url = u
            pending = None
            continue
        price = price_in(line)
        if price is None:
            if classify(line, cfg):
                product = line
            continue
        title, got = line, classify(line, cfg)
        if not got and _rest(line) <= 12:                     # "Now $329.99 at Amazon": the product is named above, or in the subject
            for cand in (product, subject):
                got = classify(cand, cfg) if cand else None
                if got:
                    title = cand
                    break
        if not got or got[0] == "sale":
            pending = None
            continue
        key = (got[1] or clean_title(title).lower(), price)
        if key in seen:
            continue
        seen.add(key)
        own = _link_for(links, clean_title(title), line)
        lead = _lead(f"{source} alert", title, own or fallback, cfg, price=price, store=store_in(line) or store_in(title) or own_store,
                     posted=posted, key=f"mail:{msg.get('Message-ID', '')}:{len(out)}", category=got)
        out.append(lead)
        pending = None if own else lead
    if not out:
        got, price = classify(subject, cfg), price_in(subject)
        if got and got[0] != "sale" and price:
            out.append(_lead(f"{source} alert", subject, fallback, cfg, price=price, store=store_in(subject) or own_store,
                             posted=posted, key=f"mail:{msg.get('Message-ID', '')}", category=got))
    return out


def fetch_inbox(cfg: dict, login: InboxLogin, now: datetime | None = None, connect=_connect):
    """Leads from recent alert emails, and a summary. Read-only: nothing in the mailbox changes."""
    ic = (cfg.get("leads") or {}).get("inbox") or {}
    senders = {str(k).lower(): str(v) for k, v in (ic.get("senders") or {}).items()}
    now = now or datetime.now(timezone.utc)
    box = _open(login, connect)
    try:
        folder = ic.get("folder", "INBOX")
        typ, _ = box.select(folder, readonly=True)
        if typ != "OK":
            raise InboxError(f"Couldn't open the {folder} folder.")
        since = (now - timedelta(days=int(ic.get("days", 14)))).strftime("%d-%b-%Y")
        ids = set()
        for domain in senders:
            typ, data = box.search(None, "SINCE", since, "FROM", domain)
            if typ == "OK" and data and data[0]:
                ids.update(data[0].split())
        ids = sorted(ids, key=int, reverse=True)[:int(ic.get("max_messages", 150))]
        leads, unread = [], []
        read = 0
        for i in ids:
            typ, data = box.fetch(i, "(BODY.PEEK[])")
            raw = next((x[1] for x in (data or []) if isinstance(x, tuple) and len(x) > 1), None)
            if typ != "OK" or not raw:
                continue
            msg = email.message_from_bytes(raw, policy=email.policy.default)
            got = parse_alert(msg, cfg, senders)
            if got is None:
                continue
            read += 1
            if got:
                leads += [l for l in got if l]
            else:
                unread.append(_squash(msg.get("Subject", ""))[:120])
        return leads, {"emails": read, "unreadable": unread[:5], "unreadable_count": len(unread)}
    finally:
        _close(box)


# ---------------------------------------------------------------- everything together

def _sort_key(l: dict):
    p = l.get("price")
    when = _date(l.get("posted"))
    return ORDER.index(l["category"]) if l["category"] in ORDER else 99, p is None, p or 0, -(when.timestamp() if when else 0)


def gather(cfg: dict, login: InboxLogin | None = None, session=None, now: datetime | None = None, connect=_connect, sleep=time.sleep) -> dict:
    now = now or datetime.now(timezone.utc)
    leads, sources = fetch_feeds(cfg, session, now, sleep)
    if login:
        st = {"name": "Your alert inbox", "kind": "inbox", "ok": False, "count": 0, "error": ""}
        try:
            got, info = fetch_inbox(cfg, login, now, connect)
            leads += got
            st.update(ok=True, count=len(got), **info)
        except InboxError as e:
            st["error"] = str(e)
        except (OSError, imaplib.IMAP4.error):
            st["error"] = "Lost the connection to the mail server."
        sources.append(st)
    out, seen = [], set()
    for l in leads:
        k = l.key or f"{clean_title(l.title).lower()}|{l.store}|{l.price}"
        if k in seen:
            continue
        seen.add(k)
        out.append(asdict(l))
    out.sort(key=_sort_key)
    return {"when": _iso(now), "leads": out, "sources": sources}


def _ago(iso: str, now: datetime) -> str:
    d = _date(iso)
    if not d:
        return ""
    h = (now - d).total_seconds() / 3600
    return "just now" if h < 1 else f"{int(h)}h ago" if h < 48 else f"{int(h // 24)} days ago"


def print_leads(res: dict, store: str | None = None, now: datetime | None = None) -> None:
    now = now or datetime.now(timezone.utc)
    rows = [l for l in res["leads"] if not store or l["store"].lower() == store.lower()]
    print(f"\nSTORE DEALS{f' at {store}' if store else ''}: {len(rows)} leads that fit your build")
    for cat in ORDER:
        group = [l for l in rows if l["category"] == cat]
        if not group:
            continue
        print(f"\n  == {LABEL[cat]} ({len(group)}) ==")
        for l in group:
            price = f"${l['price']:,.2f}" if l["price"] is not None else "see post"
            extra = f"  [{l['model']}]" if l["model"] else ""
            print(f"  {price:>11}  {(l['store'] or '?')[:14]:<14} {l['title'][:96]}{extra}")
            print(f"{'':28}{l['source']}, {_ago(l['posted'], now) or 'date unknown'}  {l['url'] or '(no link)'}")
    print("\n  Sources:")
    for s in res["sources"]:
        state = f"{s['count']} leads" if s["ok"] else f"FAILED: {s['error']}"
        if s.get("unreadable_count"):
            state += f"; {s['unreadable_count']} alert emails had nothing this app could read"
        print(f"    {s['name']}: {state}")
    print("\n  These are leads, not listings: the price comes from a deal post or alert email. Check it on the store's page before buying.")
