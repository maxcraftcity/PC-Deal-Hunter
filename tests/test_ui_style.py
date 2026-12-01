"""The window's look (Phase 3): the design tokens, readable contrast, and none of the old circuit-board decoration.
How things work is covered elsewhere; this only guards the styling and that every element id the code uses is still there."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
UI = (ROOT / "app" / "ui.html").read_text()
CSS = UI[UI.index("<style>") + 7:UI.index("</style>")]
ROOT_VARS = dict(re.findall(r"--([\w-]+):([^;}]+)", CSS[CSS.index(":root{"):CSS.index("}", CSS.index(":root{"))]))

TOKENS = {"bg": "#0B0C0E", "surface": "#121418", "raised": "#181B20", "line": "#262A31", "ink": "#E7E9EC", "mut": "#9BA1AB",
          "acc": "#FF6B1A", "ok": "#3DDC97", "warn": "#F5B841", "bad": "#FF5C5C", "radius": "6px"}


def luminance(hex_colour):
    c = [int(hex_colour.lstrip("#")[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [x / 12.92 if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contrast(a, b):
    a, b = luminance(a), luminance(b)
    return (max(a, b) + 0.05) / (min(a, b) + 0.05)


def test_design_tokens():
    for k, v in TOKENS.items():
        assert ROOT_VARS.get(k, "").strip().upper() == v.upper(), k
    assert ROOT_VARS["radius-panel"].strip() == "8px"
    assert ROOT_VARS["mono"].strip().startswith('"SF Mono"') and "-apple-system" in ROOT_VARS["sans"]


@pytest.mark.parametrize("fg,bg,least", [
    ("mut", "surface", 4.5), ("mut", "raised", 4.5), ("mut", "bg", 4.5),          # secondary text
    ("ink", "bg", 7), ("ink", "surface", 7), ("ink", "raised", 7),
    ("on-acc", "acc", 4.5),                                                     # near-black text on the orange button
    ("acc", "surface", 4.5), ("ok", "surface", 4.5), ("warn", "surface", 4.5), ("bad", "surface", 4.5),
    ("edge", "bg", 3), ("edge", "surface", 3), ("edge", "raised", 3),           # outlines of inputs and buttons
])
def test_text_and_outlines_are_readable(fg, bg, least):
    assert contrast(ROOT_VARS[fg].strip(), ROOT_VARS[bg].strip()) >= least


def test_old_decoration_is_gone():
    for old in ["font-stretch", ".arty", "'arty'", ".ret", "'ret'", "--art", "--copper", "class=\"lock\"", "#3fa9ff", "#ff9a4d", "#0a1020",
                "text-shadow", "box-shadow", "drop-shadow", "radial-gradient", "h2.sec::before", "h2.sec::after", "body::before", "chip::before"]:
        assert old not in UI, old
    # the only gradients left: the striped tax part of the price bars, flat blocks in the loading placeholder,
    # and the moving stripe of a progress bar that has no count yet
    for g in gradients(CSS):
        a, b = g.split(",")[:2]
        assert g.startswith("115deg,") or a == b or g.startswith("90deg,var(--bg) 30%"), g
    assert 'background_color="#0B0C0E"' in (ROOT / "app" / "main.py").read_text()      # no navy flash while the window opens


def gradients(css):
    """The inside of every linear-gradient(...), brackets balanced."""
    out = []
    for m in re.finditer(r"linear-gradient\(", css):
        depth, i = 1, m.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(css[i], 0)
            i += 1
        out.append(css[m.end():i - 1])
    return out


def rule(sel):
    """The declarations of the rule whose selector is exactly sel."""
    return re.search(r"(?:^|[}\n])" + re.escape(sel) + r"\{([^}]*)\}", CSS).group(1)


def test_buttons_tabs_and_lists():
    assert "background:var(--acc)" in rule("button.go") and "color:var(--on-acc)" in rule("button.go") and "gradient" not in rule("button.go")
    assert "background:transparent" in rule("button") and "border:1px solid var(--edge)" in rule("button,input,select")   # outlined
    assert "background:var(--acc)" in rule("nav button[aria-current]::after")
    assert "outline:2px solid var(--acc)" in rule(":focus-visible")
    assert "background:var(--raised)" in rule(".list .item:hover") and "border-top:1px solid var(--line)" in rule(".item")
    for sel in [".big", ".cost2 b,.amt"]:
        assert "var(--mono)" in rule(sel), sel                 # prices in SF Mono
    assert "font-variant-numeric:tabular-nums" in rule("body") and "font-variant-numeric:tabular-nums" in rule(".num")
    assert re.search(r"h1 svg\{width:22px;height:22px", CSS)
    assert not re.search(r"font:\s*(700|800)|font-weight:\s*(650|700|800)", CSS)   # headings and bold text are 600


def test_motion_is_short_and_optional():
    for t in re.findall(r"transition:([^;}]+)", CSS):
        if t == "none!important":                           # the reduced-motion rule below
            continue
        for part in t.split(","):
            m = re.search(r"([\d.]+)(m?s)", part)
            assert m and float(m.group(1)) * (1 if m.group(2) == "ms" else 1000) <= 120, t
    assert "@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}" in CSS
    assert "translateY" not in CSS and "@keyframes pulse" not in CSS and "@keyframes spin" not in CSS


def test_every_element_id_is_kept():
    ids = set(re.findall(r' id="([^"]+)"', UI)) | set(re.findall(r"\.id='([^']+)'", UI))
    before = """appVersion asof buildOut cancelBtn chk compare compareOut deals dealsAsOf dealsBtn dealsOut dealsStore error i1 i2 i3 inboxDel
        inboxMsg inboxState inboxTest info k1 k2 keyMsg keyState live logoSteel logoTile needkeys notice out parts partsAuc partsCat partsKw
        partsOut preAuc prebuilt prebuiltOut preKw prog progBar progEta progText quota repBtn runBtn s_brands s_brands_e s_budget_usd
        s_gpu_amd s_gpu_nvidia s_include_plain_used s_include_tax s_min_gpu_vram_gb s_ram_gb s_storage_tb s_zip setMsg settings target
        taxPct testBtn tri""".split()
    assert not set(before) - ids


def test_report_uses_the_same_page():
    from dealhunter.report import report_html
    page = report_html(UI, {"settings": {}, "tax": 0.06, "last": None, "categories": []})
    assert page.count("<style>") == 1 and CSS in page and "body.report header nav" in CSS



def test_price_history_on_part_rows():
    """Phase 4: a hand-drawn sparkline and a badge on part rows (Parts tab and build parts lists), built from text nodes."""
    assert "function spark(h)" in UI and "createElementNS(ns,'polyline')" in UI and "innerHTML" not in UI
    assert UI.count("p.append(...pastPrices(l),rowActs(l))") == 2
    assert "h.series.length<5" in UI                                   # never drawn from too little data
    assert "width:80px;height:20px" in rule("svg.spark")
    assert "stroke:var(--mut)" in rule("svg.spark polyline") and "fill:var(--acc)" in rule("svg.spark circle")
    assert "white-space:nowrap" in rule("small.hb")


def test_watchlist_tab():
    """Phase 5: a Watchlist tab between Store deals and Settings (so Settings is ⌘6), a star on every row, Watch on part rows."""
    assert "deals:'Store deals',watch:'Watchlist',settings:'Settings'" in UI and "b.title='⌘'+(i+1)" in UI
    for i in ("watch", "watchForm", "w_kw", "w_cat", "w_target", "w_cond", "w_msg", "watchBtn", "watchOut", "savedOut", "recheckBtn", "removeEnded"):
        assert f'id="{i}"' in UI, i
    assert '''id="watchBtn" data-run onclick="run('watches')"''' in UI                # Check now runs like a search: one at a time, with Cancel
    assert UI.count("rowActs(l)") == 3 and "starBtn('ebay',l)" in UI and "starBtn('lead',d)" in UI   # part rows, prebuilt rows, deals
    assert "body.report .rowacts,body.report button.star,body.report .exportbar{display:none}" in UI   # the saved web page has no buttons that need the app
    assert "fill:currentColor" in rule("button.star[aria-pressed=true] svg") and "innerHTML" not in UI


def test_notifications_and_automatic_checks_in_settings():
    """Phase 6: Settings > Notifications and Check automatically; Recent alerts in the Watchlist; a clicked notification opens its tab."""
    for i in ("s_notify", "s_notify_watch", "s_notify_saved", "s_notify_build", "s_quiet_hours", "testNote", "noteMsg",
              "s_check_every", "s_check_watch", "s_check_deals", "s_check_compare", "autoMsg", "autoState", "alertsBox", "alertsOut"):
        assert f'id="{i}"' in UI, i
    every = UI[UI.index('id="s_check_every"'):UI.index("</select>", UI.index('id="s_check_every"'))]
    assert re.findall(r'value="(\d+)"', every) == ["0", "2", "4", "8", "12"] and ">Off<" in every
    assert "Send a test notification" in UI and "Pop-up notifications" in UI and "about 300 eBay lookups" in UI
    assert "if(s.open_tab&&TABS[s.open_tab])show(s.open_tab)" in UI and "autoText(s.auto)" in UI


def test_inline_handlers_never_share_a_name_with_an_element():
    """Inside a form, onclick="testNote()" found the button with id="testNote" before the function, so clicking it did nothing."""
    calls = set(re.findall(r'\bon[a-z]+="(?:event\.preventDefault\(\);)?(?:void )?([A-Za-z_$][\w$]*)\(', UI))
    names = set(re.findall(r'\b(?:id|name)="([^"]+)"', UI))
    assert calls and not calls & names
    for f in calls:
        assert re.search(rf"\bfunction {re.escape(f)}\(", UI), f                    # and every handler exists


def test_export_menu_under_each_build():
    """Phase 7: an Export menu under the parts list of whichever build is shown (Best deals picks, cheapest, over budget)."""
    assert "out.append(partHead(),box,exportBar(x))" in UI
    for label in ("Copy as text", "Copy for Reddit / Discord", "Save as CSV", "Find on PCPartPicker"):
        assert f"'{label}'" in UI
    assert "st.textContent=how==='csv'?" in UI and "how==='csv'?6000:2000" in UI                  # "Copied" for 2 seconds
    assert "pywebview.api.open_link(p.url)" in UI and "body.report .exportbar" in UI
    assert "box-shadow" not in rule(".menu-list") and "position:absolute" in rule(".menu-list")


def test_iphone_settings():
    """Phase 8a: Settings > iPhone: the state, a checklist with fixes, turning it on and off, the pairing QR code, paired phones
    and keep-awake, after Check automatically."""
    for i in ("phoneForm", "phoneState", "phoneSteps", "phoneBtn", "pairBtn", "phoneAgain", "phoneMsg", "phonePair", "phoneQr", "pairCode", "pairUntil",
              "phonesBox", "phoneList", "s_phone_awake"):
        assert f'id="{i}"' in UI, i
    assert UI.index('id="autoForm"') < UI.index('id="phoneForm"') < UI.index('id="appVersion"')
    assert "createElementNS(ns,'path')" in UI and "p.setAttribute('d',q.d)" in UI and "innerHTML" not in UI   # the QR code, without markup
    assert "fill','#fff'" in UI and "close the lid" in UI and "openFix('battery')" in UI
    show = UI[UI.index("function show(t)"):UI.index("\n", UI.index("function show(t)"))]
    assert "showPhone()" in show
    assert "white-space:nowrap" not in rule(".qr") and "background:#fff" in rule(".qr")



def test_also_send_alerts_to_my_iphone():
    """Phase 8c: a Mac setting for alerts on the iPhone, saved with the other notification settings."""
    assert 'id="s_push" onchange="saveAlerts()"' in UI and "Also send alerts to my iPhone" in UI
    assert "'quiet_hours','push']" in UI and "Also sent to ${r.phones===1?'your iPhone'" in UI


def test_the_watchlist_keeps_its_recent_alerts():
    """Phase 8d: opening the Watchlist rechecks saved listings; Recent alerts stay (they come from recent, not from what the run found)."""
    assert "function asWatchlist(d){return Object.assign({},d,{alerts:d.recent||(WL&&WL.alerts)||[]})}" in UI
    assert "WL=asWatchlist(d);drawWatch('',d.note)" in UI and "const found=r.alerts||[],n=found.length" in UI and "WL=asWatchlist(r)" in UI
    assert UI.count("WL=d;") == 1 and "pywebview.api.watchlist()}catch(e){return}WL=d;" in UI and "WL=r;" not in UI   # only a plain load
