"""Store deals: deal-site feeds and price-alert emails. Made-up feeds and emails, no network."""
import imaplib
from datetime import datetime, timezone
from email.message import EmailMessage

import pytest
import requests

from dealhunter.leads import (InboxError, InboxLogin, check_inbox_login, classify, fetch_feeds, fetch_inbox, gather, inbox_from_env,
                              inbox_login, link_ok, parse_alert, parse_robots, price_in, robots_allows, store_in)

NOW = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)
DN_ITEM = """<item><title>{t}</title><link>https://www.dealnews.com/products/x/{i}.html?iref=rss-c93</link>
<guid>https://www.dealnews.com/{i}.html?iref=rss-c93</guid><pubDate>{d}</pubDate><dealnews:retailer>{r}</dealnews:retailer>
<dealnews:expires>{e}</dealnews:expires>{p}</item>"""


def dealnews(*items):
    body = "".join(DN_ITEM.format(t=t, i=i, r=r, d=d, e=e, p=f'<dealnews:price currency="USD">{p}</dealnews:price>' if p else "")
                   for i, (t, r, p, d, e) in enumerate(items))
    return ('<?xml version="1.0"?><rss version="2.0" xmlns:dealnews="https://www.dealnews.com/ns/rss/1.0.htm"><channel><title>t</title>'
            + body + "</channel></rss>").encode()


RECENT, LATER = "Mon, 30 Nov 2026 10:00:00 -0500", "2027-01-31T00:00:00-05:00"
FEED = dealnews(
    ("AMD Ryzen 7 9800X3D 8-Core Desktop Processor for $329 + free shipping", "Newegg", "329.00", RECENT, LATER),
    ("Sapphire Pulse Radeon RX 9070 XT 16GB Graphics Card for $599 + free shipping", "Best Buy", "599.00", RECENT, LATER),
    ("PNY GeForce RTX 5060 Ti 16GB Dual Fan GPU for $480", "Amazon", "480.00", RECENT, LATER),
    ("Graphics Card Cooling Fan for RTX 3070 Ti for $35", "Amazon", "35.00", RECENT, LATER),
    ("Corsair RM850e 850W 80 Plus Gold ATX 3.1 Power Supply for $89 + free shipping", "Micro Center", "89.00", RECENT, LATER),
    ("Crucial Pro 32GB (2x16GB) DDR5 6000 Desktop Memory Kit for $95", "B&amp;H Photo Video", "95.00", RECENT, LATER),
    ("Samsung 990 EVO Plus 2TB PCIe Gen 4x4 NVMe M.2 SSD for $129", "Amazon", "129.00", RECENT, LATER),
    ("Gigabyte B650 Eagle AX AM5 ATX Motherboard for $109", "Newegg", "109.00", RECENT, LATER),
    ("Best Buy Gaming Desktop Deals: Up to 30% off + free shipping", "Best Buy", "", RECENT, LATER),
    ("HP OMEN 35L Gaming Desktop w/ RTX 5080 16GB &amp; 32GB RAM for $1,799", "HP", "1799.00", RECENT, LATER),
    ("MSI Gaming Laptop w/ RTX 5070 Ti for $1,499", "Walmart", "1499.00", RECENT, LATER),
    ("Corsair RM1000e 1000W Gold Power Supply for $99", "Newegg", "99.00", RECENT, "2026-11-01T00:00:00-05:00"),
    ("AMD Ryzen 5 9600X Desktop Processor for $169", "Amazon", "169.00", "Thu, 01 Oct 2026 10:00:00 -0500", LATER),
)
ARTICLES = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>Grab an all-AMD RX 9070 XT gaming PC for $600 off</title><link>https://www.tomshardware.com/desktops/gaming-pcs/a</link>
<description>Now $2,349 at Newegg, a $600 discount.</description><pubDate>Mon, 30 Nov 2026 12:00:00 +0000</pubDate></item>
<item><title>The price dropped again on this RTX 5090 and Ryzen 9 9950X3D</title><link>https://www.tomshardware.com/desktops/gaming-pcs/b</link>
<pubDate>Mon, 30 Nov 2026 12:00:00 +0000</pubDate></item>
<item><title>Corsair RM1000x power supply drops to $139 at Best Buy</title><link>https://www.tomshardware.com/pc-components/c</link>
<pubDate>Mon, 30 Nov 2026 12:00:00 +0000</pubDate></item>
<item><title>Best Cyber Monday SSD deals 2026</title><link>https://www.tomshardware.com/pc-components/ssds/d</link>
<pubDate>Mon, 30 Nov 2026 12:00:00 +0000</pubDate></item>
<item><title>Save $400 on Apple MacBook Air 13</title><link>https://evil.example.com/e</link><pubDate>Mon, 30 Nov 2026 12:00:00 +0000</pubDate></item>
</channel></rss>"""


class Resp:
    def __init__(self, body=b"", code=200):
        self.content, self.status_code = body if isinstance(body, bytes) else body.encode(), code
        self.text = self.content.decode()


class Web:
    def __init__(self, pages):
        self.pages, self.got = pages, []

    def get(self, url, headers=None, timeout=None):
        assert "PCDealHunter" in headers["User-Agent"] and timeout
        self.got.append(url)
        v = self.pages.get(url, Resp("", 404))
        if isinstance(v, Exception):
            raise v
        return v


def leads_cfg(cfg, *feeds):
    cfg["leads"] = dict(cfg["leads"], feeds=[{"name": n, "url": u} for n, u in feeds])
    return cfg


def by_title(leads):
    return {l["title"].split(" for ")[0]: l for l in leads}


def test_dealnews_feed_keeps_only_parts_that_fit_the_build(cfg):
    leads_cfg(cfg, ("DealNews: parts", "https://dn.example/f?rss=1"))
    res = gather(cfg, session=Web({"https://dn.example/f?rss=1": Resp(FEED)}), now=NOW, sleep=lambda s: None)
    got = by_title(res["leads"])
    assert got["AMD Ryzen 7 9800X3D 8-Core Desktop Processor"]["price"] == 329 and got["AMD Ryzen 7 9800X3D 8-Core Desktop Processor"]["store"] == "Newegg"
    gpu = got["Sapphire Pulse Radeon RX 9070 XT 16GB Graphics Card"]
    assert (gpu["category"], gpu["model"], gpu["vram_gb"], gpu["store"], gpu["source"]) == ("gpu", "Radeon RX 9070 XT", 16, "Best Buy", "DealNews")
    assert got["Crucial Pro 32GB (2x16GB) DDR5 6000 Desktop Memory Kit"]["store"] == "B&H"
    assert got["Corsair RM850e 850W 80 Plus Gold ATX 3.1 Power Supply"]["category"] == "psu"
    assert got["Samsung 990 EVO Plus 2TB PCIe Gen 4x4 NVMe M.2 SSD"]["category"] == "ssd"
    assert got["Gigabyte B650 Eagle AX AM5 ATX Motherboard"]["category"] == "motherboard"
    assert got["HP OMEN 35L Gaming Desktop w/ RTX 5080 16GB & 32GB RAM"]["category"] == "prebuilt"
    sale = got["Best Buy Gaming Desktop Deals: Up to 30% off + free shipping"]
    assert sale["category"] == "sale" and sale["price"] is None
    left_out = " ".join(res["leads"][i]["title"] for i in range(len(res["leads"])))
    for t in ("RTX 5060 Ti", "Cooling Fan", "Laptop", "RM1000e", "9600X"):   # too slow, accessory, laptop, expired, too old
        assert t not in left_out
    assert res["sources"][0]["skipped"] == {"not for this build": 3, "expired": 1, "older than the age limit": 1}
    assert [l["category"] for l in res["leads"]] == sorted((l["category"] for l in res["leads"]),
                                                            key=["gpu", "cpu", "motherboard", "ram", "ssd", "psu", "case", "cooler", "prebuilt", "sale"].index)


def test_article_feeds_never_take_a_price_from_the_text(cfg):
    leads_cfg(cfg, ("Tom's Hardware: deals", "https://th.example/feed"))
    res = gather(cfg, session=Web({"https://th.example/feed": Resp(ARTICLES)}), now=NOW, sleep=lambda s: None)
    got = {l["title"]: l for l in res["leads"]}
    pc = got["Grab an all-AMD RX 9070 XT gaming PC for $600 off"]
    assert (pc["category"], pc["price"]) == ("prebuilt", None)                 # "$600 off" is a discount; $2,349 is only in the text
    assert got["The price dropped again on this RTX 5090 and Ryzen 9 9950X3D"]["category"] == "prebuilt"   # its page is a gaming-PC page
    psu = got["Corsair RM1000x power supply drops to $139 at Best Buy"]
    assert (psu["price"], psu["store"]) == (139, "Best Buy")
    assert got["Best Cyber Monday SSD deals 2026"]["category"] == "sale"
    assert "Save $400 on Apple MacBook Air 13" not in got


@pytest.mark.parametrize("text,price", [("for $329 + free shipping", 329), ("$1,299.97 @ Amazon", 1299.97), ("$600 off", None),
                                        ("drops by $2,400", None), ("Save $50: now $149.99", 149.99), ("was $199.99, now $149.99", 149.99),
                                        ("Your alert price: $340.00", None), ("under $1,500", None), ("Up to $100 back", None),
                                        ("From $710", None), ("$63.61 OUT THE DOOR ($74.99 - $16.50 off)", 63.61)])
def test_price_in(text, price):
    assert price_in(text) == price


@pytest.mark.parametrize("text,store", [("$139 at Best Buy", "Best Buy"), ("Amazon Basics 27in monitor $63 @ Woot", "Woot"),
                                        ("Dell XPS 13 for $500", ""), ("Dell XPS 13 for $500 at Dell", "Dell"), ("deal (Newegg)", "Newegg"),
                                        ("B&H has it for $99", "B&H"), ("now $329.99 at Amazon", "Amazon")])
def test_store_in(text, store):
    assert store_in(text) == store


def test_robots_rules_follow_rfc_9309():
    sd = "User-agent: *\nDisallow: /newsearch.php?*rss=*\nDisallow: /search*\nAllow: /?page=*\n\nUser-agent: badbot\nDisallow: /\n"
    rules, _ = parse_robots(sd)
    assert not robots_allows(rules, "https://x/newsearch.php?mode=frontpage&searcharea=deals&rss=1")
    assert robots_allows(rules, "https://x/newsearch.php?mode=frontpage") and robots_allows(rules, "https://x/f/123-deal")
    assert not robots_allows(rules, "https://x/search?q=gpu") and robots_allows(rules, "https://x/newsearch.php")
    mine, delay = parse_robots("User-agent: *\nAllow: /\n\nUser-agent: PCDealHunter\nUser-agent: other\nCrawl-delay: 5\nDisallow: /feeds/\n")
    assert not robots_allows(mine, "https://x/feeds/a") and robots_allows(mine, "https://x/b") and delay == 5
    longest, _ = parse_robots("User-agent: *\nDisallow: /c\nAllow: /c93/\nDisallow: /*.pdf$\n")
    assert robots_allows(longest, "https://x/c93/Computers/?rss=1") and not robots_allows(longest, "https://x/c39/")
    assert not robots_allows(longest, "https://x/a/b.pdf") and robots_allows(longest, "https://x/a/b.pdf?x=1")
    assert robots_allows(parse_robots("")[0], "https://x/anything")


def test_feeds_respect_robots_and_pause_between_requests(cfg):
    leads_cfg(cfg, ("A", "https://a.example/blocked/feed"), ("B", "https://a.example/ok/feed"), ("C", "https://b.example/feed"),
              ("D", "http://plain.example/feed"), ("E", "https://down.example/feed"), ("F", "https://forbidden.example/feed"))
    web = Web({"https://a.example/robots.txt": Resp("User-agent: *\nDisallow: /blocked/\nCrawl-delay: 4"), "https://a.example/ok/feed": Resp(FEED),
               "https://b.example/feed": Resp(b"<html>not a feed"), "https://down.example/robots.txt": requests.ConnectionError("x"),
               "https://forbidden.example/robots.txt": Resp("", 403), "https://forbidden.example/feed": Resp(FEED)})
    t, waits = [0.0], []

    def sleep(s):
        waits.append(round(s, 1))
        t[0] += s
    leads, sources = fetch_feeds(cfg, web, NOW, sleep, clock=lambda: t[0])
    st = {s["name"]: s for s in sources}
    assert "robots.txt" in st["A"]["error"] and st["B"]["ok"] and st["B"]["count"] == 8
    assert st["C"]["error"] == "The feed couldn't be read." and st["D"]["error"] == "Only https feeds are read."
    assert st["E"]["error"] == "Couldn't reach the site." and "robots.txt" in st["F"]["error"]
    assert "https://a.example/blocked/feed" not in web.got and "https://forbidden.example/feed" not in web.got
    assert waits == [4.0, 2.5]                 # a.example's own crawl delay before its feed; then b.example's robots.txt, a pause, its feed
    assert len(leads) == 8


def test_link_ok():
    assert link_ok("https://www.bestbuy.com/site/x") and link_ok("https://dealnews.com/x") and link_ok("https://www.ebay.com/itm/1")
    for bad in ("http://www.bestbuy.com/x", "https://bestbuy.com.evil.com/x", "https://evilbestbuy.com/", "javascript:alert(1)", "", None,
                "https://[::1", "file:///etc/passwd"):
        assert not link_ok(bad)


# ---------------------------------------------------------------- alert emails (made up)

def mail(frm, subject, text=None, markup=None, mid="<1@x>"):
    m = EmailMessage()
    m["From"], m["Subject"], m["Date"], m["Message-ID"] = frm, subject, "Mon, 30 Nov 2026 09:00:00 -0500", mid
    if text is not None:
        m.set_content(text)
    if markup is not None:
        if text is None:
            m.set_content(markup, subtype="html")
        else:
            m.add_alternative(markup, subtype="html")
    return m


PCPP = mail("PCPartPicker <alerts@pcpartpicker.com>", "Price Alert: AMD Ryzen 7 9800X3D", markup=(
    "<html><head><style>p{color:red}</style></head><body><p>AMD Ryzen 7 9800X3D 4.7 GHz 8-Core Processor</p><p>Your alert price: $340.00</p>"
    "<p><a href='https://pcpartpicker.com/product/abc/amd-ryzen-7-9800x3d'>Now $329.99 at Amazon</a></p>"
    "<p><a href='https://pcpartpicker.com/user/settings/'>Manage your alerts</a></p></body></html>"), mid="<p@x>")
SD = mail("Slickdeals <alerts@slickdeals.net>", "Deal Alert: rx 9070 xt", text=(
    "New deals for your alert\n\nPowerColor Reaper Radeon RX 9070 XT 16GB GPU $569.99 at Newegg\nhttps://slickdeals.net/f/111-powercolor-rx-9070-xt\n\n"
    "XFX Swift RX 9070 XT 16GB Graphics Card $589.99 at Amazon\nhttps://slickdeals.net/f/222-xfx-rx-9070-xt\n"
    "Logitech G Pro mouse $99.99 at Amazon\n\nUnsubscribe: https://slickdeals.net/unsubscribe?x=1\n"), mid="<s@x>")
VERIFY = mail("PCPartPicker <noreply@pcpartpicker.com>", "Verify your email address", text="Your code is 123456. Price: $0", mid="<v@x>")
NOTHING = mail("Slickdeals <alerts@slickdeals.net>", "Deal Alert: 4k monitor", text="LG 27in 4K monitor $249.99 at Best Buy", mid="<n@x>")
SENDERS = {"pcpartpicker.com": "PCPartPicker", "slickdeals.net": "Slickdeals"}


def test_alert_emails_become_leads(cfg):
    [cpu] = parse_alert(PCPP, cfg, SENDERS)
    assert (cpu.category, cpu.model, cpu.price, cpu.store, cpu.source) == ("cpu", "Ryzen 7 9800X3D", 329.99, "Amazon", "PCPartPicker alert")
    assert cpu.url == "https://pcpartpicker.com/product/abc/amd-ryzen-7-9800x3d"
    a, b = parse_alert(SD, cfg, SENDERS)
    assert (a.price, a.store, a.model, a.url) == (569.99, "Newegg", "Radeon RX 9070 XT", "https://slickdeals.net/f/111-powercolor-rx-9070-xt")
    assert (b.price, b.store, b.url) == (589.99, "Amazon", "https://slickdeals.net/f/222-xfx-rx-9070-xt")
    assert parse_alert(VERIFY, cfg, SENDERS) is None                                   # account email: not read
    assert parse_alert(NOTHING, cfg, SENDERS) == []                                    # an alert, but nothing for this build
    assert parse_alert(mail("Shop <a@shop.example>", "Price Alert: RX 9070 XT 16GB $500", text="x"), cfg, SENDERS) is None


class Box:
    """A made-up IMAP server."""
    def __init__(self, mails, password="right"):
        self.mails, self.password, self.calls = {str(i + 1).encode(): m for i, m in enumerate(mails)}, password, []

    def login(self, user, password):
        self.calls.append(("login", user))
        if password != self.password:
            raise imaplib.IMAP4.error("AUTHENTICATIONFAILED")

    def select(self, folder, readonly=False):
        self.calls.append(("select", folder, readonly))
        return "OK", [b"3"]

    def search(self, charset, *crit):
        self.calls.append(("search",) + crit)
        dom = crit[crit.index("FROM") + 1]
        return "OK", [b" ".join(i for i, m in self.mails.items() if dom in m["From"])]

    def fetch(self, i, what):
        self.calls.append(("fetch", what))
        return "OK", [(b"1 (BODY[] {9}", self.mails[i].as_bytes()), b")"]

    def logout(self):
        self.calls.append(("logout",))


def test_inbox_is_read_only_and_finds_alerts(cfg):
    box = Box([PCPP, SD, VERIFY, NOTHING, mail("Friend <me@gmail.com>", "RX 9070 XT 16GB for $500?", text="$500")])
    leads, info = fetch_inbox(cfg, InboxLogin("imap.example.com", "a@b.com", "right"), NOW, connect=lambda h, p: box)
    assert sorted(l.price for l in leads) == [329.99, 569.99, 589.99]
    assert info == {"emails": 3, "unreadable": ["Deal Alert: 4k monitor"], "unreadable_count": 1}
    assert ("select", "INBOX", True) in box.calls and all(c[1] == "(BODY.PEEK[])" for c in box.calls if c[0] == "fetch")
    assert box.calls[-1] == ("logout",) and not any(c[0] in ("store", "copy", "expunge") for c in box.calls)


def test_inbox_errors_are_plain(cfg):
    bad = Box([], password="other")
    with pytest.raises(InboxError, match="app password"):
        check_inbox_login(InboxLogin("imap.example.com", "a@b.com", "wrong"), connect=lambda h, p: bad)
    assert bad.calls[-1] == ("logout",)

    def down(h, p):
        raise OSError("no route")
    res = gather(leads_cfg(cfg), InboxLogin("imap.example.com", "a@b.com", "x"), session=Web({}), now=NOW, connect=down, sleep=lambda s: None)
    assert res["sources"][-1]["error"] == "Couldn't reach the mail server imap.example.com."


@pytest.mark.parametrize("user,pw,host,err", [("nope", "x", "", "full email"), ("a@gmail.com", " ", "", "app password"),
                                              ("a@outlook.com", "x", "", "Outlook"), ("a@school.edu", "x", "", "mail server"),
                                              ("a@b.com", "x", "imap.bad host;rm", "doesn't look right")])
def test_inbox_login_checks(user, pw, host, err):
    with pytest.raises(InboxError, match=err):
        inbox_login(user, pw, host)


def test_inbox_login_defaults():
    g = inbox_login(" me@gmail.com ", "abcd efgh ijkl mnop")
    assert (g.host, g.user, g.password, g.port) == ("imap.gmail.com", "me@gmail.com", "abcdefghijklmnop", 993)
    assert inbox_login("me@icloud.com", "abcd-efgh-ijkl-mnop").host == "imap.mail.me.com"
    assert inbox_from_env({}) is None and inbox_from_env({"ALERTS_IMAP_USER": "me@gmail.com", "ALERTS_IMAP_PASSWORD": "pw"}).host == "imap.gmail.com"


def test_duplicate_posts_are_shown_once(cfg):
    leads_cfg(cfg, ("DealNews: a", "https://dn.example/a"), ("DealNews: b", "https://dn.example/b"))
    web = Web({"https://dn.example/a": Resp(FEED), "https://dn.example/b": Resp(FEED)})
    res = gather(cfg, session=web, now=NOW, sleep=lambda s: None)
    assert len(res["leads"]) == 8 and sum(s["count"] for s in res["sources"]) == 16


def test_classify_uses_the_settings(cfg):
    assert classify("Crucial 32GB (2x16GB) DDR5 6000 Kit", cfg)[0] == "ram"
    cfg["requirements"]["ram_min_gb"] = 64
    assert classify("Crucial 32GB (2x16GB) DDR5 6000 Kit", cfg) is None
    cfg["requirements"]["min_gpu_vram_gb"] = 20
    assert classify("Sapphire Radeon RX 9070 XT 16GB", cfg) is None and classify("XFX Radeon RX 7900 XTX 24GB", cfg)[0] == "gpu"
