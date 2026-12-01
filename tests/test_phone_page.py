"""The iPhone app in a real, hidden WebKit window (Phase 8d). tests/phone_page.py pairs it with the real phone server and the real
Api (made-up data, a fake eBay, no network) and visits every tab; these tests check what it saw. Skipped where there's no WebKit
window to use (no pywebview, or no screen session, such as over SSH)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from dealhunter import server as sv
from dealhunter.config import app_version
from dealhunter.leads import LINK_HOSTS
from tests import phone_page as pp

ROOT = Path(__file__).parents[1]


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    pytest.importorskip("webview")
    out = tmp_path_factory.mktemp("phone") / "seen.json"
    try:
        subprocess.run([sys.executable, "-m", "tests.phone_page", str(out)], cwd=ROOT, timeout=120, capture_output=True)
    except subprocess.TimeoutExpired:
        pass                                  # what it saw before the hang is still written down
    got = json.loads(out.read_text()) if out.exists() else {}
    if not got.get("started"):
        pytest.skip(f"No WebKit window here: {got.get('error')}")
    assert got["error"] is None, got["error"]
    return got


def test_it_pairs_from_the_qr_link_as_the_home_screen_app(seen):
    assert seen["standalone"] and seen["paired"] and seen["phones"] == ["iPhone (Home Screen)"]
    assert seen["url_after"] == "/"                                                 # the code doesn't stay in the address


def test_deals_shows_the_builds_and_exports_one(seen):
    d = seen["deals"]
    assert d["title"] == "Deals" and d["rows"] >= 4 and "TOP PICK" in d["text"] and "Down $42.00" in d["text"]
    assert d["screen"] == "Best value" and d["screen_parts"] == 7 and d["charts"] >= 1 and "30-day low" in d["screen_text"]
    assert d["sheet"] == "Export" and all(x in d["sheet_text"] for x in ("Copy as text", "Save as CSV", "Find on PCPartPicker"))
    assert d["back"]


def test_a_search_runs_on_the_mac(seen):
    s = seen["search"]
    assert s["title"] == "Search" and s["modes"] == ["Parts", "Prebuilts"] and s["error"] == ""
    assert s["mac"] == {"state": "done", "kind": "parts"} and s["rows"] == 2 and "MSI RTX 4070 12GB" in s["first"]
    assert s["screen"] == "GeForce RTX 4070" and s["filters"] == "Filters"


def test_the_watchlist_shows_alerts_watches_and_saved_listings(seen):
    w = seen["watch"]
    assert w["title"] == "Watchlist" and w["alerts"] == w["mac_alerts"] == 2                # the recheck on opening keeps them
    assert w["text"].startswith("Recent alerts") and "RTX 4070 hit your price" in w["text"] and "dropped $50 to $450" in w["text"]
    assert "Price watches 2 of 15" in w["text"] and "At your price" in w["text"] and "Down $50.00" in w["text"]
    assert w["alert_opens"] == "https://www.ebay.com/itm/1"
    assert w["screen"] == "GeForce RTX 4070" and "Usual:" in w["screen_text"] and w["sheet"] == "Watch a price"


def test_store_deals_by_store(seen):
    s = seen["store"]
    assert s["title"] == "Store deals" and s["rows"] == len(pp.leads()) and s["newegg_rows"] == 2
    assert s["stores"] == ["Every store", "Amazon", "Best Buy", "Newegg"] and "Check each price on the store’s page" in s["sub"]
    assert s["screen"] == "Newegg" and "A lead, not a listing" in s["screen_text"]


def test_more(seen):
    m = seen["more"]
    assert m["title"] == "More" and f"Version {app_version()}" in m["text"] and "Connected" in m["text"]
    assert "Notifications" in m["text"] and "What you’re looking for" in m["text"] and "keys and alert inbox stay on the Mac" in m["text"]
    assert m["sheet"] == "When your Mac isn’t reachable"


def test_without_the_mac_it_keeps_the_last_results(seen):
    assert seen["away"].startswith("Your Mac isn’t reachable. Showing results from ") and seen["away_rows"] == seen["deals"]["rows"]


def test_no_errors_only_the_servers_methods_and_only_known_sites(seen):
    assert seen["js_errors"] == [] and seen["csp"] == []
    assert set(seen["called"]) <= set(sv.METHODS) | set(sv.WITH_PHONE) | {"phone_state"}
    assert {"phone_state", "start", "status", "watchlist", "recheck_saved", "alerts_seen", "store_deals", "export_text"} <= set(seen["called"])
    from urllib.parse import urlsplit
    assert seen["links"] and all(urlsplit(u).scheme == "https" and any(urlsplit(u).hostname == h or urlsplit(u).hostname.endswith("." + h)
                                                                        for h in LINK_HOSTS) for u in seen["links"])
