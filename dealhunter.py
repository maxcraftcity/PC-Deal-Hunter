#!/usr/bin/env python3
"""eBay-only PC deal hunter: parts search, prebuilt search, and a comparison."""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from dealhunter.config import load_config
from dealhunter.ebay import Cancelled, EbayClient, EbayError, write_private
from dealhunter import notify as notifier
from dealhunter.history import History, add_history
from dealhunter.leads import InboxError, check_inbox_login, gather, inbox_from_env, print_leads
from dealhunter.models import CATEGORIES
from dealhunter.report import print_compare, print_result, report_html
from dealhunter.search import compare, guess_category, search_parts, search_prebuilt
from dealhunter.serialize import compare_json

ROOT = Path(__file__).resolve().parent


def notify(msg: str):
    notifier.pick().send("Price drop", msg, "compare")


def run_compare(api, cfg, plain_used, open_it, alert) -> int:
    c = compare(api, cfg, plain_used, progress=lambda d, t, x: print(f"\r{d}/{t} searches", end="", file=sys.stderr))
    print(file=sys.stderr)
    bad = len(c.errors)
    for e in c.errors:
        print("ERROR: " + e, file=sys.stderr)
    if bad and (c.missing or bad > len(c.searches) * 0.25):
        raise EbayError(f"{bad} of {len(c.searches)} searches failed, so no comparison was made. Try again in a few minutes.")
    now, t = datetime.now(), cfg["target"]
    s = {k: t[k] for k in ("budget_usd", "include_tax", "min_gpu_vram_gb", "ram_gb", "storage_tb")}
    data = compare_json(c, s, f"{now:%b %d, %Y at %I:%M %p}")
    hist = History(ROOT / "data" / "price_history.sqlite")
    hist.record_prices({l.item_id: l for r in c.searches if r.mode == "parts" for l in r.listings}.values())
    try:                                      # history must never break a comparison
        add_history([i for b in [p["build"] for p in data["picks"]] + [data["cheapest"], data["over"]] if b for i in b["items"]], hist)
    except Exception:  # noqa: BLE001
        pass
    out = ROOT / "reports" / f"{now:%Y-%m-%d_%H%M}_compare.html"
    write_private(out, report_html((ROOT / "app" / "ui.html").read_text(),
                                   {"settings": s, "tax": cfg["location"]["tax_rate"], "last": data, "categories": []}))
    print_compare(c, cfg)
    print(f"\n{api.calls} eBay calls. Report: {out}")
    drops = []
    if not bad:                               # a failed search would look like a price change
        key = f"{sorted(s.items())}{plain_used}"
        for kind, total in (("parts", min((b.total for b in c.builds), default=None)), ("prebuilt", c.meeting[0].total if c.meeting else None)):
            prev = hist.swap(now.isoformat(), "v2-" + kind + key, total, kind) if total else None
            if prev and total < prev - 1:
                drops.append(f"{kind} down ${prev - total:,.0f} to ${total:,.0f}")
    if alert and drops:
        notify("; ".join(drops))
    if open_it:
        subprocess.run(["open", str(out)], check=False)
    return 1 if bad else 0


def positive(v: str) -> int:
    n = int(v)
    if n < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return n


def main(argv=None) -> int:
    opts = argparse.ArgumentParser(add_help=False)
    opts.add_argument("--graded-only", dest="plain_used", action="store_const", const=False, default=None,
                      help='leave out ungraded "Used" listings')
    finds = argparse.ArgumentParser(add_help=False, parents=[opts])
    finds.add_argument("--auctions", action="store_true", help="include auctions (current bid shown)")
    finds.add_argument("--limit", type=positive)
    ap = argparse.ArgumentParser(description=__doc__)
    sp = ap.add_subparsers(dest="cmd", required=True)
    p = sp.add_parser("parts", parents=[finds], help="search PC parts")
    p.add_argument("keyword", nargs="+")
    p.add_argument("--category", choices=CATEGORIES)
    p = sp.add_parser("prebuilt", parents=[finds], help="search prebuilt gaming PCs")
    p.add_argument("keyword", nargs="*", default=["gaming PC"])
    p = sp.add_parser("compare", parents=[opts], help="best value, cheapest and fastest, across parts and prebuilts")
    p.add_argument("--no-open", action="store_true")
    p.add_argument("--notify", action="store_true")
    sp.add_parser("watch", parents=[opts], help="repeat compare and notify on drops")
    sp.add_parser("check-keys", help="test the eBay credentials")
    p = sp.add_parser("leads", help="store deals from deal sites and your alert inbox (leads only, never used in builds)")
    p.add_argument("--store", help='only deals at this store, like "Best Buy"')
    p.add_argument("--no-inbox", action="store_true", help="skip the alert inbox")
    sp.add_parser("check-inbox", help="test the alert inbox sign-in in .env")
    a = ap.parse_args(argv)
    cfg = load_config()
    try:
        if a.cmd == "check-keys":
            EbayClient(cfg, ROOT).token(force=True)
            print("eBay credentials work.")
        elif a.cmd == "leads":
            res = gather(cfg, None if a.no_inbox else inbox_from_env())
            print_leads(res, a.store)
            return 0 if any(s["ok"] for s in res["sources"]) else 1
        elif a.cmd == "check-inbox":
            login = inbox_from_env()
            if not login:
                print("Add ALERTS_IMAP_USER and ALERTS_IMAP_PASSWORD to .env first (README: Alert inbox).", file=sys.stderr)
                return 2
            check_inbox_login(login)
            print(f"The alert inbox sign-in works ({login.user} on {login.host}).")
        elif a.cmd == "parts":
            code, api = 0, EbayClient(cfg, ROOT)
            for kw in a.keyword:
                cat = a.category or guess_category(kw, cfg)
                if not cat:
                    print(f'Can\'t tell what kind of part "{kw}" is; add --category', file=sys.stderr)
                    code = 2
                    continue
                r = search_parts(api, cfg, kw, cat, a.plain_used, a.auctions, a.limit)
                History(ROOT / "data" / "price_history.sqlite").record_prices(r.listings)
                print_result(r)
                code = code or int(bool(r.errors))
            return code
        elif a.cmd == "prebuilt":
            r = search_prebuilt(EbayClient(cfg, ROOT), cfg, " ".join(a.keyword), a.plain_used, a.auctions, a.limit)
            print_result(r)
            return int(bool(r.errors))
        elif a.cmd == "compare":
            return run_compare(EbayClient(cfg, ROOT), cfg, a.plain_used, not (a.no_open or a.notify), a.notify)
        elif a.cmd == "watch":
            while True:
                try:
                    run_compare(EbayClient(cfg, ROOT), cfg, a.plain_used, False, True)
                except Exception as e:  # noqa: BLE001 - keep watching
                    print(f"ERROR: {e}", file=sys.stderr)
                time.sleep(max(30, cfg["watch"]["interval_minutes"]) * 60)
    except (EbayError, InboxError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, Cancelled):
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
