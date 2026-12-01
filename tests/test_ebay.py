import threading
import time

import pytest
import requests
from .conftest import ident, mk
from dealhunter.ebay import Cancelled, EbayClient, EbayDown, EbayError, EbayLimit
from dealhunter.report import report_html
from dealhunter.search import compare, search_parts, search_prebuilt, to_listing


class R:
    def __init__(self, j, code=200, headers=None):
        self.j, self.status_code, self.text, self.headers = j, code, str(j), headers or {}

    def json(self):
        if isinstance(self.j, str):
            raise ValueError("not json")
        return self.j


def item(i, title, price, ship="0", cond="1000", pct="99.5", n=500, **kw):
    return dict({"itemId": str(i), "title": title, "price": {"value": str(price)}, "conditionId": cond, "condition": "c",
                 "shippingOptions": [{"shippingCost": {"value": ship}}] if ship is not None else [], "buyingOptions": ["FIXED_PRICE"],
                 "seller": {"feedbackPercentage": pct, "feedbackScore": n}, "itemWebUrl": "https://www.ebay.com/itm/1?x=1"}, **kw)


class Fake:
    groups = {}

    def __init__(self, items=(), details=None):
        self.items, self.details, self.tokens, self.calls, self.fail, self.offline, self.left = list(items), details or {}, 0, [], [], False, 100

    def post(self, url, **kw):
        if self.offline:
            raise requests.ConnectionError("no")
        assert kw["data"] == {"grant_type": "client_credentials", "scope": "https://api.ebay.com/oauth/api_scope"}
        self.tokens += 1
        return R({"access_token": f"t{self.tokens}", "expires_in": 7200})

    def get(self, url, params=None, headers=None, **kw):
        if self.offline:
            raise requests.ConnectionError("no")
        if "rate_limit" in url:
            return R({"rateLimits": [{"resources": [{"name": "buy.browse", "rates": [{"limit": 5000, "remaining": self.left, "reset": "2026-11-25T08:00:00.000Z"}]}]}]})
        self.calls.append((url, params, headers))
        if self.fail:
            f = self.fail.pop(0)
            return f if isinstance(f, R) else R({}, f)
        if "default_category_tree" in url:
            return R({"categoryTreeId": "0"})
        if "suggestions" in url:
            return R({"categorySuggestions": [{"category": {"categoryId": c, "categoryName": n}} for c, n in
                     (("9", "Other"), ("179", "PC Desktops & All-In-Ones"), ("27386", "Graphics/Video Cards"))]})
        if "item_group" in url:
            return R(self.groups)
        if "item_summary" in url:
            return R({"itemSummaries": self.items})
        return R(self.details.get(url.rsplit("/", 1)[1], {"itemId": "x"}))


@pytest.fixture
def api(cfg, tmp_path, monkeypatch):
    monkeypatch.setenv("EBAY_CLIENT_ID", "id")
    monkeypatch.setenv("EBAY_CLIENT_SECRET", "secret")
    monkeypatch.setattr(EbayClient, "_wait", lambda self, s: None)
    return lambda *a, **k: EbayClient(cfg, tmp_path, Fake(*a, **k))


def test_token_cached_and_refreshed(api):
    c = api()
    assert c.token() == c.token() == "t1"
    assert api().token() == "t1"                     # from disk
    c._token["expires"] = time.time() + 10
    assert c.token() == "t2"
    c.s.fail = [401]
    c.get("/x")
    assert c.s.calls[-1][2]["Authorization"] == "Bearer t3"


def test_retry_errors_and_bad_replies(api):
    c = api()
    c.s.fail = [500, R("<html>"), 429]
    assert c.get("/x")
    for bad in ([404], [500] * 4, [R("<html>")] * 4):
        c.s.fail = bad
        with pytest.raises(EbayError):
            c.get("/x")


def test_offline_stops_quickly(api):
    c = api()
    c.token()
    c.s.offline = True
    with pytest.raises(EbayDown, match="internet"):
        c.get("/x")
    with pytest.raises(EbayDown):
        EbayClient(c.cfg, c.cache / "other", c.s).token()


def test_daily_limit_is_reported_once(api):
    c = api()
    c.s.left, c.s.fail = 0, [429] * 50
    with pytest.raises(EbayLimit, match="5,000 eBay lookups"):
        c.get("/x")
    n = len(c.s.calls)
    with pytest.raises(EbayLimit):
        c.get("/x")
    assert len(c.s.calls) == n


def test_corrupt_caches_are_ignored(api, tmp_path):
    (tmp_path / "cache").mkdir()
    for f, t in (("ebay_token.json", "[1]"), ("ebay_categories.json", "null"), ("responses.sqlite", "junk")):
        (tmp_path / "cache" / f).write_text(t)
    c = api([item(1, "MSI RTX 4070 12GB", 500)])
    assert c.category_id("prebuilt") == "179" and search_parts(c, c.cfg, "RTX 4070", "gpu").listings


def test_category_from_taxonomy(api):
    c = api()
    assert c.category_id("prebuilt") == "179"
    n = len(c.s.calls)
    assert c.category_id("prebuilt") == "179" and len(c.s.calls) == n
    with pytest.raises(EbayError):
        c.category_id("psu")                         # nothing matching suggested -> never guess


def test_second_search_uses_the_cache(api, cfg):
    c = api([item(1, "RTX 4070 12GB", 500, cond="3000")])
    search_parts(c, cfg, "RTX 4070", "gpu")
    n = len(c.s.calls)
    again = EbayClient(cfg, c.cache.parent, c.s)
    assert search_parts(again, cfg, "RTX 4070", "gpu").listings and len(c.s.calls) == n


def test_parts_rules_and_sort(api, cfg):
    c = api([item(1, "MSI RTX 4070 12GB", 500, "20"), item(2, "ASUS RTX 4070 12GB", 510), item(3, "RTX 4070 Super", 490),
             item(4, "RTX 4070 12GB", 300, pct="97.0"), item(5, "RTX 4070 12GB", 300, n=10), item(6, "RTX 4070 for parts", 300),
             item(7, "RTX 4070 12GB", 480, ship=None), item(11, "RTX 4070 12GB", 300, ship=None), item(8, "RTX 4070 12GB", 300, cond="3000"),
             item(9, "RTX 4070 12GB", 400, cond="2500"), item(10, "RTX 4070 12GB", 300, itemGroupType="SELLER_DEFINED_VARIATIONS"),
             item(12, None, "x"), {"itemId": "13"}, item(14, "RTX 4070 12GB", 5, pct="abc")],
            {"9": {"description": "Has artifacting."}, "7": {"shippingOptions": [{"shippingCost": {"value": "35"}}]}, "11": {"itemId": "11"}})
    r = search_parts(c, cfg, "RTX 4070", "gpu", plain_used=False)
    assert [(l.item_id, l.total) for l in r.listings] == [("2", 510), ("7", 515), ("1", 520)]
    q = next(p for u, p, h in c.s.calls if "item_summary" in u)
    assert "FIXED_PRICE}" in q["filter"] and "AUCTION" not in q["filter"] and "7000" not in q["filter"]


def test_parts_outside_the_known_models(api, cfg):
    c = api([item(1, "EVGA RTX 3060 12GB", 200), item(2, "MSI RTX 3060 Ti", 190), item(3, "Backplate for RTX 3060", 50), item(4, "ASUS RTX 4060 Ti 16GB", 300)])
    assert [l.item_id for l in search_parts(c, cfg, "RTX 3060", "gpu").listings] == ["1"]


def test_prebuilt_uses_item_specifics(api, cfg):
    c = api([item(1, "Gaming PC RX 7800 XT", 1200, cond="2500"), item(2, "Gaming PC RX 7800 XT 32GB RAM no SSD", 900, cond="2500"),
             item(3, "Gaming PC RTX 4070 16GB RAM 1TB SSD i7-13700F", 1000)],
            {"1": {"localizedAspects": [{"name": "RAM Size", "value": "32 GB"}, {"name": "SSD Capacity", "value": "1 TB"},
                                        {"name": "Processor", "value": "AMD Ryzen 7 7700"}]}, "3": {"itemId": "3"}})
    r = search_prebuilt(c, cfg, "gaming PC")
    assert {(l.item_id, l.verdict) for l in r.listings} == {("3", "near"), ("1", "meets")}


def test_bait_processor_is_caught(api, cfg):
    c = api([item(1, "RYZEN 7-9800X3D Gaming Desktop PC RX 7800 XT 1TB SSD 32GB", 1200)],
            {"1": {"localizedAspects": [{"name": "Processor", "value": "RYZEN 7-3700X 8 CORE"}], "description": "CPU: Ryzen 7 3700X"}})
    l = search_prebuilt(c, cfg, "x").listings[0]
    assert l.verdict != "meets" and "3700X" in l.specs["cpu"] and any("old processor" in r for r in l.reasons)


def test_configurable_listing_options(api, cfg):
    t = "i5-13400F Gaming PC RTX 4060 5070 Ti 32GB RAM 1TB SSD"
    c = api([item("v1|9|0", t, 500, itemGroupType="SELLER_DEFINED_VARIATIONS", itemGroupHref="https://x/?item_group_id=9")])

    def var(i, gpu, price):
        x = item(f"v1|9|{i}", t, price)
        x.update(seller={}, localizedAspects=[{"name": "GRAPHICS CARD", "value": gpu}, {"name": "GPU", "value": "RTX 5070 Ti"}, {"name": "RAM Size", "value": "32 GB"}])
        return x
    c.s.groups = {"items": [var(1, "NO GPU ADD YOURS", 500), var(2, "RTX 4060 8 GB", 800), var(3, "RTX 5070 Ti 16GB", 1600), var(4, "USE YOUR OWN", 550)],
                  "commonDescriptions": [{"description": "The no GPU option ships without a card."}]}
    r = search_prebuilt(c, cfg, "x")
    assert [(l.option, l.total, l.verdict) for l in r.listings] == [("RTX 5070 Ti 16GB", 1600, "meets")]
    assert r.listings[0].url.endswith("/itm/9?var=3") and r.listings[0].specs["ram_gb"] == 32


def test_auctions_are_never_matches(api, cfg):
    c = api([item(1, "i7-13700K Gaming PC RX 7800 XT 32GB RAM 1TB SSD", 400, buyingOptions=["AUCTION"], currentBidPrice={"value": "401"}, bidCount=0)])
    assert [l.verdict for l in search_prebuilt(c, cfg, "x", auctions=True).listings] == ["auction"]


def test_non_usd_and_garbage(cfg):
    assert to_listing(dict(item(1, "t", 5), price={"value": "5", "currency": "EUR"}), "gpu")[0] is None
    assert to_listing(item(1, "t", 5, buyingOptions=None), "gpu")[0]
    assert to_listing({"price": {"value": "abc"}}, "gpu")[1] == "unreadable listing"


def test_cancel_stops_compare(api, cfg, monkeypatch):
    c = api()
    monkeypatch.setattr(c, "category_id", lambda n: "1")
    threading.Timer(0.05, c.stop.set).start()
    monkeypatch.setattr(c.s, "get", lambda *a, **k: (time.sleep(0.05), R({"itemSummaries": []}))[1])
    with pytest.raises(Cancelled):
        compare(c, cfg)


def test_report_escapes_listing_text():
    h = report_html("<html><script>app()</script>", {"t": "</script><script>alert(1)</script>"})
    assert h.count("</script>") == 2 and "alert(1)" in h and "<script>alert" not in h
