"""Exporting a build: as text, as a Markdown table for Reddit or Discord (in PCPartPicker's markup style), as a CSV file in
Downloads, and as PCPartPicker searches, one per part. PCPartPicker can't import a list, so these help rebuild it there."""
from __future__ import annotations

import csv
import io
import math
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, urlsplit

from .models import CATEGORIES

ORDER = ["cpu", "cooler", "motherboard", "ram", "ssd", "gpu", "case", "psu"]          # PCPartPicker's order
NAME = {"cpu": "Processor", "cooler": "CPU cooler", "motherboard": "Motherboard", "ram": "RAM", "ssd": "Storage", "gpu": "Graphics card",
        "case": "Case", "psu": "Power supply"}
PCPP = {"cpu": "CPU", "cooler": "CPU Cooler", "motherboard": "Motherboard", "ram": "Memory", "ssd": "Storage", "gpu": "Video Card",
        "case": "Case", "psu": "Power Supply"}
MAX_ITEMS = 20
_NOISE = re.compile(r"\b(brand[\s-]?new|new|sealed|open[\s-]?box|refurbished|used|tested|working|fast|free|shipping|ships?|lot|oem|bulk)\b|[^\w\s.+\-/]", re.I)


def _text(s, n: int) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def _num(v) -> float | None:
    try:
        v = float(v)
    except (TypeError, ValueError):
        return None
    return round(v, 2) if math.isfinite(v) and 0 <= v < 1e6 else None


def _ebay(url) -> str:
    """The listing's link if it is an https eBay link, else ''."""
    try:
        u = urlsplit(str(url or ""))
    except ValueError:
        return ""
    host = (u.hostname or "").lower()
    return f"https://{host}{u.path}" if u.scheme == "https" and (host == "ebay.com" or host.endswith(".ebay.com")) and not u.query else ""


def clean(build, label="", when="") -> dict | None:
    """A build sent from the window, checked: only parts, sensible prices, eBay links. None if there's nothing usable."""
    if not isinstance(build, dict) or not isinstance(build.get("items"), list):
        return None
    items = []
    for x in build["items"][:MAX_ITEMS]:
        if not isinstance(x, dict) or x.get("category") not in CATEGORIES:
            continue
        price, ship = _num(x.get("price")), _num(x.get("shipping")) or 0.0
        if price is None:
            continue
        items.append({"category": x["category"], "model": _text(x.get("model_name") or x.get("spec_text"), 80), "title": _text(x.get("title"), 220),
                      "url": _ebay(x.get("url")), "price": price, "shipping": ship, "total": round(price + ship, 2),
                      "condition": _text(x.get("condition"), 60)})
    if not items:
        return None
    items.sort(key=lambda i: ORDER.index(i["category"]))
    return {"label": _text(label, 80) or "PC build", "when": _text(when, 40), "items": items}


def condition(s: str) -> str:
    """The way the app says it: "Good - Refurbished" -> "Refurbished, good"."""
    return re.sub(r"^(.+) - Refurbished$", lambda m: "Refurbished, " + m[1].lower(), s) if s else "Not stated"


def money(v: float) -> str:
    return f"${v:,.2f}"


def totals(b: dict, tax: float) -> tuple[float, float, float]:
    """(parts and shipping, estimated tax, total with tax), rounded the way the app rounds them."""
    sub = round(sum(i["total"] for i in b["items"]), 2)
    with_tax = round(sub * (1 + tax), 2)
    return sub, round(with_tax - sub, 2), with_tax


def pct(tax: float) -> str:
    return f"{tax * 100:g}%"


def day(when: str) -> str:
    """"Nov 30, 2026 at 06:46 PM" -> "Nov 30, 2026"."""
    return when.split(" at ")[0] if when else datetime.now().strftime("%b %d, %Y")


def as_text(b: dict, tax: float) -> str:
    sub, t, total = totals(b, tax)
    out = [b["label"], f"Prices from eBay, {b['when'] or day('')}. Each price includes shipping.", ""]
    for i in b["items"]:
        ship = f"{money(i['price'])} + {money(i['shipping'])} shipping" if i["shipping"] else "free shipping"
        out.append(f"{NAME[i['category']]}: {i['model'] or i['title']}")
        out.append(f"  {money(i['total'])} ({ship}), {condition(i['condition']).lower()}")
        if i["title"] and i["title"] != i["model"]:
            out.append(f"  {i['title']}")
        if i["url"]:
            out.append(f"  {i['url']}")
        out.append("")
    out += [f"Parts and shipping: {money(sub)}", f"Estimated tax ({pct(tax)}): {money(t)}", f"Total with tax: {money(total)}"]
    return "\n".join(out) + "\n"


def md(s: str) -> str:
    """Text that can't break a Markdown table or turn into formatting."""
    return re.sub(r"([\\|\[\]*_`~<>])", r"\\\1", s)


def as_markdown(b: dict, tax: float) -> str:
    """A table in the style of PCPartPicker's markup, which Reddit and Discord show as a parts list."""
    sub, _, total = totals(b, tax)
    out = [f"**{md(b['label'])}**", "", "Type|Item|Price", ":----|:----|:----"]
    for i in b["items"]:
        name = md(i["model"] or i["title"])
        item = f"{name}: [{md(i['title'])}]({i['url']})" if i["url"] and i["title"] else name
        out.append(f"**{PCPP[i['category']]}** | {item} | {money(i['total'])} @ eBay ({md(condition(i['condition']).lower())})")
    out += [" | *Prices include shipping* |", f" | **Total** | **{money(sub)}**", f" | **Total with estimated tax ({pct(tax)})** | **{money(total)}**",
            f" | Prices from eBay, {md(day(b['when']))} |"]
    return "\n".join(out) + "\n"


def _cell(v) -> str:
    """A CSV cell a spreadsheet won't run as a formula."""
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def as_csv(b: dict, tax: float) -> str:
    sub, t, total = totals(b, tax)
    f = io.StringIO()
    w = csv.writer(f, lineterminator="\r\n")
    w.writerow(["Part", "Model", "Listing", "Condition", "Price", "Shipping", "Price + shipping", "Link"])
    for i in b["items"]:
        w.writerow([_cell(x) for x in (NAME[i["category"]], i["model"], i["title"], condition(i["condition"]), f"{i['price']:.2f}",
                                        f"{i['shipping']:.2f}", f"{i['total']:.2f}", i["url"])])
    w.writerow([])
    for k, v in (("Parts and shipping", sub), (f"Estimated tax ({pct(tax)})", t), ("Total with tax", total)):
        w.writerow([k, "", "", "", "", "", f"{v:.2f}", ""])
    w.writerow([_cell(f"Prices from eBay, {b['when'] or day('')}. {b['label']}")])
    return f.getvalue()


def csv_path(b: dict, folder: Path, today: datetime | None = None) -> Path:
    """~/Downloads/PC Deal Hunter - Best value RX 7900 XT - 2026-11-30.csv, with (2), (3)... if that name is taken."""
    label = re.sub(r"\s+", " ", re.sub(r"[^\w\s\-]", " ", b["label"])).strip()[:60] or "build"
    stem = f"PC Deal Hunter - {label} - {(today or datetime.now()):%Y-%m-%d}"
    p, n = folder / f"{stem}.csv", 2
    while p.exists():
        p, n = folder / f"{stem} ({n}).csv", n + 1
    return p


def save_csv(b: dict, tax: float, folder: Path | None = None, today: datetime | None = None) -> Path:
    folder = folder or Path.home() / "Downloads"
    folder.mkdir(parents=True, exist_ok=True)
    p = csv_path(b, folder, today)
    p.write_text(as_csv(b, tax), encoding="utf-8-sig")     # the mark tells Excel it's UTF-8; Numbers doesn't mind
    return p


def search_words(i: dict) -> str:
    """What to search PCPartPicker for. Graphics cards and processors: the model. Other parts: the product name from the title,
    since the app's own names for them (like "ATX case") are kinds of parts, not products."""
    if i["category"] in ("gpu", "cpu") and i["model"]:
        return i["model"]
    words = _NOISE.sub(" ", i["title"] or i["model"]).split()[:7]
    while words and words[-1].lower() in ("with", "for", "and", "of", "the", "in", "x", "-"):
        words.pop()                               # don't end on a filler word
    return " ".join(words) or i["model"]


def finder(b: dict) -> list[dict]:
    """One PCPartPicker search per part, for the checklist."""
    return [{"part": NAME[i["category"]], "model": i["model"] or i["title"], "query": search_words(i),
             "url": "https://pcpartpicker.com/search/?q=" + quote_plus(search_words(i))} for i in b["items"]]


def copy(text: str, appkit: bool = True, run=subprocess.run) -> bool:
    """Put text on the clipboard: through macOS's pasteboard (what the app's window toolkit uses), or pbcopy if that fails."""
    if appkit:
        try:
            from AppKit import NSPasteboard, NSPasteboardTypeString
            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            if pb.setString_forType_(text, NSPasteboardTypeString):
                return True
        except Exception:  # noqa: BLE001
            pass
    try:
        env = dict(os.environ, LANG="en_US.UTF-8")             # without it pbcopy garbles anything that isn't plain ASCII
        return run(["pbcopy"], input=text, text=True, timeout=10, check=False, env=env).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def reveal(path: Path, run=subprocess.run) -> None:
    """Show the file in Finder."""
    try:
        run(["open", "-R", str(path)], timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        pass
