"""The Watchlist (Phase 5): price watches, alert-once rules, leads, the eBay lookup reserve, saved listings and their rechecks."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from dealhunter import watch as wl
from dealhunter.ebay import EbayClient, EbayDown, EbayError
from .test_ebay import Fake, R, item

NOW = datetime(2026, 11, 30, 18, 0, tzinfo=timezone.utc)


@pytest.fixture
def ebay(cfg, tmp_path, monkeypatch):
    """A client on a fake eBay: no network, no disk cache between calls."""
    monkeypatch.setattr(EbayClient, "_wait", lambda self, s: None)
    monkeypatch.setattr(EbayClient, "category_id", lambda self, name: "1")        # the fake only knows a few categories

    def make(items=(), details=None):
        return EbayClient(cfg, tmp_path, Fake(items, details), keys=("id-id-id-id", "secret-secret"), save_token=False)
    return make


def watch(cfg, keyword="RX 9070 XT", category="gpu", target=600, used=False, **kw):
    w, why = wl.new_watch({"keyword": keyword, "category": category, "target": target, "used": used, **kw}, cfg, [], NOW)
    assert w, why
    return w


CARDS = [item(1, "Sapphire PULSE Radeon RX 9070 XT 16GB", 610), item(2, "XFX Swift Radeon RX 9070 XT 16GB", 640),
         item(3, "ASRock Radeon RX 9070 XT 16GB used", 520, cond="3000")]


# ---------------------------------------------------------------- making watches
@pytest.mark.parametrize("form,why", [
    (None, "couldn't be read"), ({"keyword": "  ", "category": "gpu", "target": 500}, "Type the part"),
    ({"keyword": "RX 9070 XT", "category": "laptop", "target": 500}, "kind of part"),
    ({"keyword": "RX 9070 XT", "category": "gpu", "target": "cheap"}, "most you want to pay"),
    ({"keyword": "RX 9070 XT", "category": "gpu", "target": 0}, "from $1"), ({"keyword": "RX 9070 XT", "category": "gpu", "target": "nan"}, "from $1"),
    ({"keyword": "RX 9070 XT", "category": "gpu", "target": 99999}, "from $1"),
])
def test_bad_watches_are_refused(cfg, form, why):
    w, msg = wl.new_watch(form, cfg, [])
    assert w is None and why in msg


def test_known_models_are_watched_exactly(cfg):
    w = watch(cfg, "rx 9070 xt", target="549.999")
    assert (w["model_key"], w["model_name"], w["target"], w["used"]) == ("rx-9070-xt", cfg["gpu_table"]["rx-9070-xt"]["name"], 550.0, False)
    r = watch(cfg, "32GB DDR5", "ram", 90, used=True)
    assert r["model_key"] is None and r["used"]                                    # free words, like a Parts search
    k = watch(cfg, "32GB DDR5-5200", "ram", 90, model_key="ddr5-32gb-2x16-5200-clna", model_name="32GB DDR5-5200 (2x16GB)")
    assert k["model_key"] == "ddr5-32gb-2x16-5200-clna"                             # from a part row's Watch button
    assert watch(cfg, "x", "ram", 9, model_key="bad key!")["model_key"] is None


def test_same_watch_changes_its_target_and_15_is_the_most(cfg):
    ws = []
    first, _ = wl.new_watch({"keyword": "RX 9070 XT", "category": "gpu", "target": 600}, cfg, ws)
    again, _ = wl.new_watch({"keyword": "rx 9070 xt", "category": "gpu", "target": 575}, cfg, ws)
    assert again is first and len(ws) == 1 and first["target"] == 575
    wl.new_watch({"keyword": "RX 9070 XT", "category": "gpu", "target": 575, "used": True}, cfg, ws)
    assert len(ws) == 2                                                              # new + used is a different watch
    for n in range(13):
        assert wl.new_watch({"keyword": f"kit {n}", "category": "ram", "target": 90}, cfg, ws)[0]
    w, why = wl.new_watch({"keyword": "one more", "category": "ram", "target": 90}, cfg, ws)
    assert w is None and "up to 15" in why and len(ws) == 15
    assert wl.new_watch({"keyword": "kit 3", "category": "ram", "target": 80}, cfg, ws)[0]["target"] == 80    # changing one still works


def test_cards_of_a_brand_turned_off_cant_be_watched(cfg):
    cfg["requirements"]["gpu_brands"] = ["nvidia"]
    w, why = wl.new_watch({"keyword": "RX 9070 XT", "category": "gpu", "target": 500}, cfg, [])
    assert w is None and "AMD cards are turned off" in why
    assert wl.new_watch({"keyword": "RTX 5070 Ti", "category": "gpu", "target": 700}, cfg, [])[0]


# ---------------------------------------------------------------- checking watches
def test_a_watch_hits_once_and_again_only_for_a_real_change(cfg, ebay):
    w = watch(cfg, target=615)
    a = wl.check_watch(ebay(CARDS), cfg, w, [], now=NOW)
    assert w["hit"] and w["best"]["total"] == 610 and w["best"]["item_id"] == "1" and w["checked"] == NOW.isoformat()
    assert a["kind"] == "watch" and a["title"] == "RX 9070 XT hit your price" and a["body"] == "$610 on eBay (target $615)"
    assert wl.check_watch(ebay(CARDS), cfg, w, [], now=NOW) is None and w["hit"]       # the same listing at the same price: no repeat
    cards = [item(1, "Sapphire PULSE Radeon RX 9070 XT 16GB", 600)] + CARDS[1:]
    assert wl.check_watch(ebay(cards), cfg, w, [], now=NOW) is None                    # 1.6% cheaper: not worth saying again
    cards[0] = item(1, "Sapphire PULSE Radeon RX 9070 XT 16GB", 591.70)
    assert wl.check_watch(ebay(cards), cfg, w, [], now=NOW)                            # 3% under the price it alerted at
    cards = [item(9, "PowerColor Reaper Radeon RX 9070 XT 16GB", 605)] + CARDS[1:]
    assert wl.check_watch(ebay(cards), cfg, w, [], now=NOW)["body"].startswith("$605")   # a different listing
    cards = [item(1, "Sapphire PULSE Radeon RX 9070 XT 16GB", 591.70)] + CARDS[1:]
    assert wl.check_watch(ebay(cards), cfg, w, [], now=NOW) is None                    # back to one already alerted: no repeat


def test_a_watch_that_isnt_hit_and_new_only(cfg, ebay):
    w = watch(cfg, target=500)
    assert wl.check_watch(ebay(CARDS), cfg, w, [], now=NOW) is None
    assert not w["hit"] and w["best"]["total"] == 610                                  # the used card at $520 isn't new
    w = watch(cfg, target=500, used=True)
    wl.check_watch(ebay(CARDS), cfg, w, [], now=NOW)
    assert w["best"]["total"] == 520 and not w["hit"]
    w = watch(cfg, "RTX 5080", target=900)
    wl.check_watch(ebay(CARDS), cfg, w, [], now=NOW)
    assert w["best"] is None and "Nothing on eBay" in w["note"]                        # only that model counts


def test_the_brand_setting_applies_to_checks(cfg, ebay):
    w = watch(cfg, target=700)
    cfg["requirements"]["gpu_brands"] = ["nvidia"]
    wl.check_watch(ebay(CARDS), cfg, w, [], now=NOW)
    assert w["best"] is None and not w["hit"]


LEAD = {"source": "DealNews", "store": "Newegg", "price": 529.0, "url": "https://www.dealnews.com/x.html", "title": "XFX Radeon RX 9070 XT 16GB for $529",
        "posted": "2026-11-29T10:00:00+00:00", "expires": "", "category": "gpu", "model": "Radeon RX 9070 XT", "key": "k1"}


def test_store_deals_count_as_leads(cfg, ebay):
    w = watch(cfg, target=550)
    a = wl.check_watch(ebay(CARDS), cfg, w, [LEAD], now=NOW)
    assert w["hit"] and w["lead"]["price"] == 529 and w["best"]["total"] == 610
    assert a["body"] == "DealNews says $529 at Newegg (target $550). A lead: check the store's price." and a["url"] == LEAD["url"]
    assert wl.check_watch(ebay(CARDS), cfg, w, [LEAD], now=NOW) is None                # no repeats for the same post
    for other in (dict(LEAD, expires="2026-11-30T12:00:00+00:00"), dict(LEAD, category="prebuilt"), dict(LEAD, price=None),
                  dict(LEAD, model="Radeon RX 9070", title="RX 9070 for $480"), dict(LEAD, url=""), dict(LEAD, price=True)):
        w2 = watch(cfg, target=550)
        wl.check_watch(ebay(CARDS), cfg, w2, [other, "junk"], now=NOW)
        assert w2["lead"] is None and not w2["hit"], other
    w3 = watch(cfg, target=550)
    wl.check_watch(ebay(CARDS), cfg, w3, [dict(LEAD, price=650)], now=NOW)
    assert w3["lead"] is None                                                          # eBay is cheaper: no need for the post
    k = watch(cfg, "32GB DDR5", "ram", 90, used=True)
    wl.check_watch(ebay([]), cfg, k, [dict(LEAD, category="ram", model="32GB DDR5-6000 (2x16GB)", title="Corsair 32GB DDR5 6000 kit for $85", price=85)], now=NOW)
    assert k["hit"] and k["lead"]["price"] == 85                                       # words match too
    assert wl.lead_says({"source": "", "price": 99.5, "store": ""}) == "A deal site says $99.50."


def test_checks_keep_1000_lookups_for_searches(cfg, ebay):
    ws = [watch(cfg, target=615), watch(cfg, target=615, used=True), watch(cfg, "RTX 5080", target=900)]
    api = ebay(CARDS)
    alerts, note = wl.check_watches(api, cfg, ws, [], left=1020, now=NOW)
    assert not alerts and api.calls == 0 and "3 watches weren't checked" in note and "1,000" in note
    alerts, note = wl.check_watches(api, cfg, ws, [], left=1000 + wl.PER_WATCH - 1, now=NOW)
    assert not alerts and api.calls == 0                                               # not even room for one watch's worst case
    alerts, note = wl.check_watches(api, cfg, ws, [], left=1000 + wl.PER_WATCH, now=NOW)
    assert len(alerts) == 1 and 0 < api.calls < wl.PER_WATCH and "2 watches weren't checked" in note and not ws[1]["checked"]
    alerts, note = wl.check_watches(ebay(CARDS), cfg, [ws[2]], [], left=1000 + wl.PER_WATCH, now=NOW)
    assert note == "" and ws[2]["checked"]
    for w in ws:
        w["checked"], w["alerts"] = "", {}
    alerts, note = wl.check_watches(ebay(CARDS), cfg, ws, [], left=5000, now=NOW)
    assert len(alerts) == 2 and note == "" and all(w["checked"] for w in ws)
    alerts, note = wl.check_watches(ebay(CARDS), cfg, ws, [], left=None, now=NOW)       # eBay wouldn't say: a fixed cap
    assert note == ""
    steps = []
    wl.check_watches(ebay(CARDS), cfg, ws, [], left=5000, now=NOW, progress=lambda *a: steps.append(a))
    assert [s[:2] for s in steps] == [(0, 3), (1, 3), (2, 3)] and steps[0][2] == "Checking RX 9070 XT"


def test_trouble_during_checks(cfg, ebay, monkeypatch):
    ws = [watch(cfg, target=615), watch(cfg, "Ryzen 7 9800X3D", "cpu", 330)]
    def boom(*a, **k):
        raise EbayError("odd reply")
    monkeypatch.setattr(wl, "search_parts", boom)
    alerts, note = wl.check_watches(ebay(), cfg, ws, [], left=5000, now=NOW)
    assert not alerts and all("tried again" in w["note"] for w in ws)
    def down(*a, **k):
        raise EbayDown("offline")
    monkeypatch.setattr(wl, "search_parts", down)
    with pytest.raises(EbayDown):                                                      # offline or out of lookups: the check stops
        wl.check_watches(ebay(), cfg, ws, [], left=5000, now=NOW)


def test_listings_seen_by_watches_are_collected_for_price_history(cfg, ebay):
    seen = []
    wl.check_watches(ebay(CARDS), cfg, [watch(cfg, target=615, used=True)], [], left=5000, now=NOW, seen=seen)
    assert sorted(l.total for l in seen) == [520, 610, 640]


# ---------------------------------------------------------------- saved listings
def ebay_row(i="111", price=100.0, **kw):
    return {"kind": "ebay", "item_id": i, "title": f"Listing {i}", "url": f"https://www.ebay.com/itm/{i}", "price": price, "shipping": 5,
            "category": "gpu", "condition": "New", **kw}


def test_saving_listings(cfg):
    e, _ = wl.saved_entry(ebay_row(), NOW)
    assert (e["key"], e["total"], e["saved_total"], e["source"], e["status"], e["saved_at"]) == ("ebay:111", 105, 105, "eBay", "saved", NOW.isoformat())
    lead, _ = wl.saved_entry({"kind": "lead", "key": "k1", "title": "Ryzen 7 9800X3D for $329", "url": LEAD["url"], "price": None,
                              "source": "DealNews", "store": "Amazon", "category": "cpu"}, NOW)
    assert lead["key"] == "lead:k1" and lead["saved_total"] is None and lead["store"] == "Amazon"
    for bad in [None, {"kind": "other"}, ebay_row(url="https://evil.example/itm/1"), ebay_row(url="http://www.ebay.com/itm/1"), ebay_row(i="1 2"),
                ebay_row(price=None), ebay_row(title=""), ebay_row(price="inf")]:
        assert wl.saved_entry(bad)[0] is None, bad
    items = []
    assert wl.add_saved(items, e)[0] is e and wl.add_saved(items, wl.saved_entry(ebay_row())[0])[0] is e and len(items) == 1   # saved once
    for n in range(99):
        wl.add_saved(items, wl.saved_entry(ebay_row(str(n)))[0])
    x, why = wl.add_saved(items, wl.saved_entry(ebay_row("extra"))[0])
    assert x is None and "up to 100" in why and len(items) == 100


def saved(i, price=100.0, **kw):
    e = wl.saved_entry(ebay_row(i, price, **kw), NOW - timedelta(days=1))[0]
    return e


def detail(price, ship="5", **kw):
    return {"itemId": "x", "title": "t", "price": {"value": str(price)}, "shippingOptions": [{"shippingCost": {"value": ship}}],
            "buyingOptions": ["FIXED_PRICE"], **kw}


def test_rechecking_saved_listings(cfg, ebay):
    soon = (NOW + timedelta(hours=5)).isoformat()
    items = [saved("1"), saved("2"), saved("3"), saved("4"), saved("5", auction=True), saved("6"),
             wl.saved_entry({"kind": "lead", "key": "k", "title": "A deal", "url": LEAD["url"], "price": 50}, NOW)[0]]
    details = {"1": detail(100), "2": detail(90), "3": detail(120),
               "5": detail(0, currentBidPrice={"value": "140"}, buyingOptions=["AUCTION"], itemEndDate=soon),
               "6": detail(100, estimatedAvailabilities=[{"estimatedAvailabilityStatus": "OUT_OF_STOCK"}])}
    api = ebay(details=details)
    real = api.s.get

    def get(url, params=None, headers=None, **kw):
        if url.endswith("/item/4"):
            return R({}, 404)                                                         # ended: eBay doesn't know it any more
        return real(url, params, headers, **kw)
    api.s.get = get
    alerts, note = wl.recheck_saved(api, items, left=5000, now=NOW)
    st = {x["key"]: x for x in items}
    assert st["ebay:1"]["status"] == "available" and st["ebay:1"]["now_total"] == 105
    assert st["ebay:2"]["status"] == "changed" and st["ebay:2"]["now_total"] == 95
    assert st["ebay:3"]["status"] == "changed" and st["ebay:3"]["now_total"] == 125
    assert st["ebay:4"]["status"] == "gone" and st["ebay:6"]["status"] == "gone"
    assert st["ebay:5"]["status"] == "ending" and st["ebay:5"]["now_total"] == 145
    assert st["lead:k"]["status"] == "saved" and not st["lead:k"]["checked"]           # leads can't be rechecked
    assert sorted(a["kind"] for a in alerts) == ["ending", "gone", "gone", "price_drop"] and note == ""
    drop = next(a for a in alerts if a["kind"] == "price_drop")
    assert drop["title"] == "Saved: Listing 2 dropped $10 to $95" and drop["body"] == "Listing 2"
    assert next(a for a in alerts if a["kind"] == "gone")["title"] == "Saved: Listing 4 has ended or sold"
    again, _ = wl.recheck_saved(api, items, left=5000, now=NOW)
    assert again == []                                                                 # nothing said twice, ended ones aren't looked up
    details["2"] = detail(80)
    api._items.clear()
    again, _ = wl.recheck_saved(api, items, left=5000, now=NOW)
    assert [a["kind"] for a in again] == ["price_drop"] and again[0]["title"] == "Saved: Listing 2 dropped $10 to $85"


def test_an_auction_past_its_end_is_gone(cfg, ebay):
    items = [saved("1", auction=True)]
    wl.recheck_saved(ebay(details={"1": detail(0, currentBidPrice={"value": "150"}, buyingOptions=["AUCTION"],
                                                itemEndDate=(NOW - timedelta(minutes=5)).isoformat())}), items, left=5000, now=NOW)
    assert items[0]["status"] == "gone"


def test_rechecks_use_at_most_40_lookups_and_keep_1000(cfg, ebay):
    items = [saved(str(n)) for n in range(55)]
    api = ebay(details={str(n): detail(100) for n in range(55)})
    _, note = wl.recheck_saved(api, items, left=5000, now=NOW)
    assert api.calls == 40 and "15 more listings will be rechecked next time" in note
    assert sum(1 for x in items if x["checked"]) == 40
    api = ebay(details={str(n): detail(100) for n in range(55)})
    wl.recheck_saved(api, items, left=5000, now=NOW + timedelta(hours=2))
    assert all(x["checked"] for x in items)                                            # the longest-unchecked go first
    api = ebay()
    _, note = wl.recheck_saved(api, items, left=1010, now=NOW)
    assert api.calls == 10
    api = ebay()
    _, note = wl.recheck_saved(api, items, left=900, now=NOW)
    assert api.calls == 0 and "weren't rechecked" in note and "1,000" in note
    api = ebay()
    api.s.offline = True
    _, note = wl.recheck_saved(api, items, left=None, now=NOW)
    assert "couldn't be reached" in note


# ---------------------------------------------------------------- the files
def test_store_files(tmp_path):
    s = wl.Store(tmp_path / "saved.json", "items")
    assert s.load() == {"items": []}
    assert s.save({"items": [{"a": 1}, "junk"]})
    assert s.load() == {"items": [{"a": 1}]}                                           # anything that isn't an entry is dropped
    assert (tmp_path / "saved.json").stat().st_mode & 0o077 == 0                       # readable only by you
    for junk in ("{", "[]", '{"items": 3}', "null"):
        (tmp_path / "saved.json").write_text(junk)
        assert s.load() == {"items": []}
        assert (tmp_path / "saved.damaged").read_text() == junk                        # set aside, not overwritten
    blocked = wl.Store(tmp_path / "file" / "x.json", "items")
    (tmp_path / "file").write_text("a file where the folder should be")
    assert blocked.load() == {"items": []} and blocked.save({"items": []}) is False
    assert json.loads(json.dumps(wl.Store(tmp_path / "w.json", "watches").load())) == {"watches": []}


def test_only_parts_the_app_recognizes_count(cfg, ebay):
    kits = [item(1, "CORSAIR Vengeance 32GB (2 x 16GB) 262-Pin DDR5 SO-DIMM DDR5 4800", 70),
            item(2, "CORSAIR Vengeance 32GB (2x16GB) DDR5 6000MHz CL30 Desktop Memory", 95)]
    w = watch(cfg, "32GB DDR5", "ram", 80, used=True)
    wl.check_watch(ebay(kits), cfg, w, [], now=NOW)
    assert w["best"]["total"] == 95 and not w["hit"]                                  # the cheaper laptop kit isn't a desktop part
