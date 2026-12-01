"""Exporting a build (Phase 7): text, a Reddit/Discord table, CSV, PCPartPicker searches, the clipboard and the Downloads file.
Checked against a saved build (made-up listings, with characters that could break each format)."""
import csv
import io
import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from dealhunter import export

SAVED = json.loads((Path(__file__).parent / "data" / "export_build.json").read_text())


@pytest.fixture
def b():
    return export.clean(SAVED["build"], SAVED["label"], SAVED["when"])


TEXT = """Best value: RX 9070 XT
Prices from eBay, Nov 30, 2026 at 06:46 PM. Each price includes shipping.

Processor: Ryzen 7 7700X
  $175.50 ($169.00 + $6.50 shipping), used
  AMD Ryzen 7 7700X 8-Core AM5 Processor
  https://www.ebay.com/itm/103

CPU cooler: Tower cooler
  $34.53 (free shipping), new
  Thermalright Peerless Assassin 120 SE CPU Air Cooler for AM5
  https://www.ebay.com/itm/108

Motherboard: B650 ATX board
  $149.98 ($139.99 + $9.99 shipping), new
  MSI B650 GAMING PLUS WIFI AM5 ATX Motherboard
  https://www.ebay.com/itm/105

RAM: DDR5 32GB (2x16GB) 6000 CL30
  $94.50 (free shipping), new
  =CORSAIR Vengeance 32GB (2x16GB) DDR5 6000MHz CL30
  https://www.ebay.com/itm/104

Storage: NVMe Gen4 2TB SSD
  $149.99 (free shipping), refurbished, excellent
  Samsung 990 PRO 2TB PCIe 4.0 NVMe M.2 SSD
  https://www.ebay.com/itm/106

Graphics card: Radeon RX 9070 XT
  $599.99 (free shipping), open box
  XFX Swift AMD Radeon RX 9070 XT 16GB | White *OC* [Open Box]
  https://www.ebay.com/itm/101

Case: ATX case
  $79.99 ($69.99 + $10.00 shipping), new
  Montech AIR 903 MAX ATX Mid Tower Case w/ 4 Fans
  https://www.ebay.com/itm/107

Power supply: 850W 80+ Gold PSU
  $99.99 (free shipping), new
  New Corsair RM850e 850W 80 Plus Gold Fully Modular Power Supply
  https://www.ebay.com/itm/102

Parts and shipping: $1,384.47
Estimated tax (6%): $83.07
Total with tax: $1,467.54
"""

MARKDOWN = r"""**Best value: RX 9070 XT**

Type|Item|Price
:----|:----|:----
**CPU** | Ryzen 7 7700X: [AMD Ryzen 7 7700X 8-Core AM5 Processor](https://www.ebay.com/itm/103) | $175.50 @ eBay (used)
**CPU Cooler** | Tower cooler: [Thermalright Peerless Assassin 120 SE CPU Air Cooler for AM5](https://www.ebay.com/itm/108) | $34.53 @ eBay (new)
**Motherboard** | B650 ATX board: [MSI B650 GAMING PLUS WIFI AM5 ATX Motherboard](https://www.ebay.com/itm/105) | $149.98 @ eBay (new)
**Memory** | DDR5 32GB (2x16GB) 6000 CL30: [=CORSAIR Vengeance 32GB (2x16GB) DDR5 6000MHz CL30](https://www.ebay.com/itm/104) | $94.50 @ eBay (new)
**Storage** | NVMe Gen4 2TB SSD: [Samsung 990 PRO 2TB PCIe 4.0 NVMe M.2 SSD](https://www.ebay.com/itm/106) | $149.99 @ eBay (refurbished, excellent)
**Video Card** | Radeon RX 9070 XT: [XFX Swift AMD Radeon RX 9070 XT 16GB \| White \*OC\* \[Open Box\]](https://www.ebay.com/itm/101) | $599.99 @ eBay (open box)
**Case** | ATX case: [Montech AIR 903 MAX ATX Mid Tower Case w/ 4 Fans](https://www.ebay.com/itm/107) | $79.99 @ eBay (new)
**Power Supply** | 850W 80+ Gold PSU: [New Corsair RM850e 850W 80 Plus Gold Fully Modular Power Supply](https://www.ebay.com/itm/102) | $99.99 @ eBay (new)
 | *Prices include shipping* |
 | **Total** | **$1,384.47**
 | **Total with estimated tax (6%)** | **$1,467.54**
 | Prices from eBay, Nov 30, 2026 |
"""


def test_text(b):
    assert export.as_text(b, 0.06) == TEXT


def test_markdown_for_reddit_and_discord(b):
    md = export.as_markdown(b, 0.06)
    assert md == MARKDOWN
    for line in md.splitlines()[4:12]:                                              # a | inside a title can't add a column
        assert line.replace("\\|", "").count("|") == 2


def test_csv(b):
    rows = list(csv.reader(io.StringIO(export.as_csv(b, 0.06))))
    assert rows[0] == ["Part", "Model", "Listing", "Condition", "Price", "Shipping", "Price + shipping", "Link"]
    assert rows[1] == ["Processor", "Ryzen 7 7700X", "AMD Ryzen 7 7700X 8-Core AM5 Processor", "Used", "169.00", "6.50", "175.50", "https://www.ebay.com/itm/103"]
    assert rows[4][2] == "'=CORSAIR Vengeance 32GB (2x16GB) DDR5 6000MHz CL30"          # a spreadsheet won't run it as a formula
    assert rows[5][3] == "Refurbished, excellent" and [r[0] for r in rows[1:9]] == [export.NAME[c] for c in export.ORDER]
    assert rows[9] == [] and rows[10] == ["Parts and shipping", "", "", "", "", "", "1384.47", ""]
    assert rows[11][0] == "Estimated tax (6%)" and rows[11][6] == "83.07" and rows[12][:1] + rows[12][6:7] == ["Total with tax", "1467.54"]
    assert rows[13] == ["Prices from eBay, Nov 30, 2026 at 06:46 PM. Best value: RX 9070 XT"] and len(rows) == 14
    assert sum(float(r[6]) for r in rows[1:9]) == pytest.approx(1384.47)


def test_the_totals_match_the_app(b):
    assert export.totals(b, 0.06) == (1384.47, 83.07, 1467.54)                     # the app: round(total * 1.06, 2)
    assert export.totals(b, 0) == (1384.47, 0, 1384.47)


def test_builds_from_the_window_are_checked():
    for junk in (None, [], {"items": "x"}, {"items": []}, {"items": [{"category": "prebuilt", "price": 900}]}, {"items": [{"category": "gpu", "price": "free"}]}):
        assert export.clean(junk) is None, junk
    one = {"category": "gpu", "model_name": "RTX 5080", "title": "t", "price": 999, "url": "https://evil.example/itm/1"}
    c = export.clean({"items": [one, dict(one, url="http://www.ebay.com/itm/2"), dict(one, url="https://www.ebay.com/itm/3?track=x"),
                               dict(one, url="https://www.ebay.com/itm/4"), dict(one, price=-1)]})
    assert [i["url"] for i in c["items"]] == ["", "", "", "https://www.ebay.com/itm/4"] and c["label"] == "PC build"
    assert "](" not in export.as_markdown(c, 0.06).splitlines()[4]                    # no link at all rather than a strange one
    assert len(export.clean({"items": [one] * 50})["items"]) == export.MAX_ITEMS


def test_pcpartpicker_searches(b):
    f = {p["part"]: p for p in export.finder(b)}
    assert f["Graphics card"]["query"] == "Radeon RX 9070 XT" and f["Processor"]["query"] == "Ryzen 7 7700X"
    assert f["Power supply"]["query"] == "Corsair RM850e 850W 80 Plus Gold Fully"      # the product, not "850W 80+ Gold PSU"
    assert f["RAM"]["query"] == "CORSAIR Vengeance 32GB 2x16GB DDR5 6000MHz CL30"
    assert f["Graphics card"]["url"] == "https://pcpartpicker.com/search/?q=Radeon+RX+9070+XT"
    assert export.search_words({"category": "cooler", "model": "x", "title": "Rosewill Gaming CPU Air Cooler RWGCM2-51D with Digital Display"}) \
        == "Rosewill Gaming CPU Air Cooler RWGCM2-51D"                                # doesn't end on "with"
    assert all(p["url"].startswith("https://pcpartpicker.com/search/?q=") for p in f.values())


def test_csv_goes_to_downloads_with_a_date(b, tmp_path):
    day = datetime(2026, 11, 30)
    p1 = export.save_csv(b, 0.06, tmp_path / "Downloads", day)
    p2 = export.save_csv(b, 0.06, tmp_path / "Downloads", day)
    assert p1.name == "PC Deal Hunter - Best value RX 9070 XT - 2026-11-30.csv" and p2.name == "PC Deal Hunter - Best value RX 9070 XT - 2026-11-30 (2).csv"
    assert p1.read_bytes() == b"\xef\xbb\xbf" + export.as_csv(b, 0.06).encode()        # marked as UTF-8 for Excel, lines end in CRLF


def test_clipboard_falls_back_to_pbcopy():
    ran = []
    def run(cmd, **k):
        ran.append((cmd, k))
        return subprocess.CompletedProcess(cmd, 0)
    assert export.copy("Prices — $1,384.47", appkit=False, run=run)
    assert ran[0][0] == ["pbcopy"] and ran[0][1]["input"] == "Prices — $1,384.47" and ran[0][1]["env"]["LANG"] == "en_US.UTF-8"
    assert not export.copy("x", appkit=False, run=lambda cmd, **k: subprocess.CompletedProcess(cmd, 1))
    def gone(cmd, **k):
        raise OSError("no pbcopy")
    assert not export.copy("x", appkit=False, run=gone)


def test_finder_shows_the_file():
    ran = []
    export.reveal(Path("/x/y.csv"), run=lambda cmd, **k: ran.append(cmd))
    assert ran == [["open", "-R", "/x/y.csv"]]
