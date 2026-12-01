"""The iPhone app (Phase 8b): app/mobile.html, its manifest and its service worker. How it looks and moves is checked by hand
on a phone; these guard the rules: text nodes only, links checked, 44 pt targets, 16 px inputs, safe areas, the API it may call,
offline copies that survive updates, and that an update is always picked up."""
import json
import re
import subprocess
from pathlib import Path

import pytest

from dealhunter import server as sv

ROOT = Path(__file__).parents[1]
MOBILE = (ROOT / "app" / "mobile.html").read_text()
CSS = MOBILE[MOBILE.index("<style>") + 7:MOBILE.index("</style>")]
JS = MOBILE[MOBILE.index("<script>") + 8:MOBILE.index("</script>")]
SW = (ROOT / "app" / "mobile" / "sw.js").read_text()
MANIFEST = json.loads((ROOT / "app" / "mobile" / "manifest.webmanifest").read_text())
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")


def rule(sel):
    m = re.search(r"(?:^|}|\*/)\s*" + re.escape(sel) + r"\{([^}]*)\}", CSS)
    assert m, sel
    return m.group(1)


def test_built_from_text_nodes_and_only_talks_to_its_own_mac():
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "window.open("):
        assert bad not in MOBILE and bad not in SW, bad
    assert set(re.findall(r"https?://[^'\"\s)]+", JS)) == {"http://www.w3.org/2000/svg"}     # no address but its own (and SVG's name)
    assert re.findall(r"fetch\(([^,)]+)", JS) == ["path", "'/healthz'"]                       # the API and the version check, both on the Mac
    assert "HEAD={'Content-Type':'application/json','X-DealHunter':'1'}" in JS and "credentials:'same-origin'" in JS


def test_links_are_checked_and_open_in_safari():
    assert "function safeUrl(u,ebay)" in JS and "hs=ebay?['ebay.com']:HOSTS" in JS and "x.protocol==='https:'" in JS
    assert "a.target='_blank';a.rel='noopener noreferrer'" in JS
    assert JS.count(".href=") == JS.count("x.href=u") + JS.count("a.href=u") + JS.count("a.href=URL.createObjectURL(f)")   # only checked links


def test_only_the_servers_methods_and_never_the_macs_settings():
    called = set(re.findall(r"api\('(\w+)'", JS))
    assert called == set(sv.METHODS) | set(sv.WITH_PHONE)
    assert "/api/pair" in JS and not re.search(r"save_keys|save_inbox|set_auto|phone_", JS)
    assert re.findall(r"api\('save_settings',\{\[(\w+)\]", JS) == ["k"] and "setNote('notify_watch'" in JS   # only the shared alert choices


def test_installs_as_an_app():
    for tag in ('name="apple-mobile-web-app-capable" content="yes"', 'name="apple-mobile-web-app-status-bar-style" content="black-translucent"',
                'content="width=device-width,initial-scale=1,viewport-fit=cover"', 'rel="manifest" href="/manifest.webmanifest"',
                'rel="apple-touch-icon" href="/icons/icon-180.png"', 'name="theme-color" content="#0B0C0E"'):
        assert tag in MOBILE, tag
    shots = re.findall(r'media="screen and \(device-width: (\d+)px\) and \(device-height: (\d+)px\) and \(-webkit-device-pixel-ratio: (\d)\) '
                       r'and \(orientation: portrait\)" href="/launch/(\d+)x(\d+)\.png"', MOBILE)
    assert [(int(w), int(h), int(cw), int(ch), int(r)) for cw, ch, r, w, h in shots] == list(sv.LAUNCH)
    assert all(w == cw * r and h == ch * r for w, h, cw, ch, r in sv.LAUNCH)
    assert "STANDALONE=navigator.standalone===true||matchMedia('(display-mode: standalone)').matches" in JS
    assert "Add it to your Home Screen" in JS and "store.set('dh_tip','1')" in JS                 # the Safari tip, once


def test_manifest():
    assert MANIFEST["display"] == "standalone" and MANIFEST["start_url"] == MANIFEST["scope"] == "/"
    assert MANIFEST["background_color"] == MANIFEST["theme_color"] == "#0B0C0E"
    assert [i["sizes"] for i in MANIFEST["icons"]] == ["180x180", "192x192", "512x512"]
    assert all(i["src"] in sv.STATIC and i["type"] == "image/png" for i in MANIFEST["icons"])


def test_layout_and_touch_like_ios():
    assert "TABS=[['deals','Deals'],['search','Search'],['watch','Watchlist'],['store','Store deals'],['more','More']]" in JS
    for v in ("env(safe-area-inset-top)", "env(safe-area-inset-bottom)", "env(safe-area-inset-left)", "env(safe-area-inset-right)"):
        assert v in CSS
    assert "overscroll-behavior:none" in rule("body") and "touch-action:manipulation" in rule("body") and "overflow:hidden" in rule("body")
    assert "overflow-y:auto" in rule(".pane,.screen") and "overscroll-behavior:none" in rule(".pane,.screen")      # panes scroll on their own
    assert "font:-apple-system-body" in rule("html") and "font-size:max(16px,1rem)" in rule("input,select")      # Dynamic Type; iOS never zooms
    for sel in (".tabbar button", ".seg button", ".navb", ".chip", ".prog .btn", "h2.sec button", ".away button", ".kv", ".row"):
        assert re.search(r"min-height:(4[4-9]|5\d)px", rule(sel)) or "min-height:calc(" in rule(sel), sel
    assert "min-height:50px" in rule(".btn") and "width:44px;height:44px" in rule(".ckl") and "width:92px" in rule("li.sw .acts button")
    assert ":hover" not in CSS                                                                     # nothing needs a mouse
    assert "font-variant-numeric:tabular-nums" in rule(".num,.amt,.big") and '"SF Mono"' in CSS


def test_motion():
    assert "--ease:cubic-bezier(.32,.72,0,1)" in CSS and "--dur:300ms" in CSS
    assert "@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}" in CSS
    assert "REDUCE=matchMedia('(prefers-reduced-motion: reduce)')" in JS


def test_native_patterns():
    assert "function push(title,fill)" in JS and "back.append(ico('back')" in JS                    # screens slide in, with a back chevron
    assert "function edgeSwipe(s,under){if(!STANDALONE)return;" in JS and "t.clientX>24" in JS       # swipe from the left edge
    assert "function sheet(title,fill,done)" in JS and "el('div','grab')" in JS and "if(dy>90)close()" in JS
    assert JS.count("sheet('") >= 4                                                                # filters, watch, export, help
    assert "filterSheet" in JS and "watchSheet" in JS
    assert "{label:'Remove',del:true" in JS and "saveAct('ebay',l)" in JS and "saveAct('lead',d)" in JS   # swipe left: Save or Remove
    for pane in ("p_deals", "p_watch", "p_store"):
        assert f"pullToRefresh($('{pane}')" in JS, pane
    assert "el('div','prog'" in JS and "btn('Cancel',cancel" in JS and ".querySelector('.prog')" in JS
    assert "el('div','seg')" in JS and "'New only'" in JS and "'New or used'" in JS
    assert "classList.toggle('show',p.scrollTop>" in JS                                             # large titles shrink into the bar


def test_same_features_as_the_mac():
    for f in ("function verdict(", "function choiceRow(", "function buildDetail(", "function byCard(", "function preList(", "function spark(",
              "function pastPrices(", "function drawSearch(", "function drawStore(", "function drawWatch(", "function exportSheet(", "function finder("):
        assert f in JS, f
    assert "x.perf/lo).toFixed(2)}x 4K speed" in JS and "'Top pick'" in JS and "h.badge&&el('span','hb',h.badge)" in JS
    assert "navigator.share({text:r.text})" in JS and "navigator.canShare({files:[f]})" in JS        # Copy uses the share sheet
    for label in ("Copy as text", "Copy for Reddit / Discord", "Save as CSV", "Find on PCPartPicker"):
        assert f"'{label}'" in JS


def test_the_watchlist_keeps_its_recent_alerts():
    """A recheck or a check of the watches sends back the Watchlist with the alerts that run found; Recent alerts come from recent."""
    assert "const asWatchlist=d=>Object.assign({},d,{alerts:d.recent||(WL&&WL.alerts)||[]})" in JS
    assert "WL=asWatchlist(d);remember('watch',WL)" in JS and "const n=(r.alerts||[]).length;WL=asWatchlist(r)" in JS
    assert JS.count("WL=d;") == 1 and "await api('watchlist');WL=d;" in JS and "WL=r;" not in JS     # only a plain load uses it as is


def test_offline_copies_survive_updates():
    assert "caches.open('dh-data')" in JS and "Showing results from ${when(t)}" in JS and "Your Mac isn’t reachable." in JS
    assert "function helpSheet()" in JS and "Your Mac is asleep" in JS and "Tailscale is off on this iPhone" in JS
    assert "SHELL = 'dh-shell-' + BUILD" in SW and "k.startsWith('dh-shell-') && k !== SHELL" in SW
    assert "dh-data" not in SW.split("'use strict';", 1)[1].replace("\"dh-data\"", "")             # updates never touch saved results
    assert "if (r.method !== 'GET'" in SW                                                          # the API always goes to the Mac
    assert "forgetData()" in JS[JS.index("function unpaired("):JS.index("function pairScreen(")]    # unpaired: saved results are deleted


def test_updates_are_picked_up():
    assert "const BUILD='{{BUILD}}'" in JS and "const BUILD = '{{BUILD}}'" in SW
    assert "e.respondWith(soon(fetch(r), WAIT)" in SW and "if (!res.ok) throw" in SW                # the page always comes from the Mac first
    assert "self.skipWaiting()" in SW and "self.clients.claim()" in SW
    check = JS[JS.index("async function checkVersion()"):JS.index("function boot()")]
    assert "fetch('/healthz',{cache:'no-store'})" in check and "h.build===BUILD" in check and "location.reload()" in check
    assert "sessionStorage.getItem('dh_reload')===h.build" in check                                 # never a reload loop
    assert "document.addEventListener('visibilitychange'" in JS and "checkVersion();" in JS          # on opening, and coming back
    assert "toast('Updated to '+VERSION)" in JS and "store.set('dh_version',VERSION)" in JS
    assert "register('/sw.js',{updateViaCache:'none'})" in JS


def test_pairing_from_the_qr_code_or_a_typed_code():
    assert "location.hash" in JS and "history.replaceState(null,'','/')" in JS
    assert "post('/api/pair',{code:i.value,app:STANDALONE?'home':'safari'})" in JS
    assert "i.autocomplete='one-time-code'" in JS


@pytest.mark.skipif(not JSC.exists(), reason="JavaScriptCore's jsc isn't on this Mac")
@pytest.mark.parametrize("name,code", [("mobile.html", JS), ("ui.html", None), ("sw.js", SW)])
def test_scripts_parse(name, code, tmp_path):
    if code is None:
        code = "\n".join(re.findall(r"<script>(.*?)</script>", (ROOT / "app" / name).read_text(), re.S))
    f = tmp_path / "page.js"
    f.write_text(code)
    r = subprocess.run([str(JSC), "-e", f"checkSyntax({str(f)!r})"], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stdout + r.stderr



def test_notifications_on_the_iphone():
    """Phase 8c: iOS allows them only from the Home Screen app and after a tap, so the switch asks from the tap itself, and each
    reason they can't be turned on is explained."""
    notes = JS[JS.index("async function drawNotes(o)"):JS.index("function seenAlerts()")]
    assert "if(!STANDALONE)" in notes and "Add to Home Screen" in notes and "iOS 16.4 or later" in notes
    assert "Notification.permission==='denied'" in notes and "Settings › Notifications › Deal Hunter" in notes
    on = JS[JS.index("async function pushOn(o)"):JS.index("async function pushOff(o)")]
    assert on.index("Notification.requestPermission()") < on.index("await subscribe()")       # permission first, from the tap
    assert "pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key})" in JS and "api('push_on',sub.toJSON())" in JS
    assert "sub.unsubscribe()" in JS and "api('push_off')" in JS and "api('push_test')" in JS
    assert "if(t==='watch'){loadWatch(true);seenAlerts()}" in JS and "navigator.clearAppBadge()" in JS     # the badge clears in the Watchlist
    assert "addEventListener('message',e=>{if(e.data&&e.data.open)openFrom(e.data.open)})" in JS and "#open=" in JS
    assert "watchDetail(w);else if(v)savedDetail(v)" in JS                                     # a tap opens the watch or saved listing


def test_the_service_worker_shows_pushes_and_opens_their_screen():
    push = SW[SW.index("addEventListener('push'"):SW.index("addEventListener('notificationclick'")]
    assert "self.registration.showNotification(" in push and "e.waitUntil(" in push            # iOS needs every push shown
    assert "self.navigator.setAppBadge(d.badge)" in push and "self.navigator.clearAppBadge()" in push and "typeof d.badge === 'number'" in push
    click = SW[SW.index("addEventListener('notificationclick'"):]
    assert "postMessage({open})" in click and "openWindow('/#open=' + encodeURIComponent(JSON.stringify(open)))" in click
