"""Terminal output, and the web-page version of a comparison (the app's own screen, with the data built in)."""
from __future__ import annotations

import json

LABEL = {"meets": "MEETS TARGET", "near": "NEAR MISS", "unverified": "NOT ENOUGH INFORMATION", "auction": "AUCTIONS (PRICE WILL RISE)"}


def spec_text(s: dict) -> str:
    st = s.get("storage_tb")
    return " | ".join([s.get("gpu") or "GPU ?", s.get("cpu") or "CPU ?",
                       f"{s['ram_gb']:g}GB RAM" if s.get("ram_gb") else "RAM ?",
                       f"{st:g}TB storage" if st else "storage ?"])


def _row(l, specs=False):
    print(f"\n  ${l.total:,.2f}  (${l.price:,.2f} + ${l.shipping:,.2f} shipping)"
          f"{'  [AUCTION, current bid]' if l.auction else ''}  {l.condition}")
    print(f"    {l.title}")
    if specs:
        print(f"    {spec_text(l.specs)}")
    for r in l.reasons + l.notes:
        print(f"    - {r}")
    print(f"    seller {l.seller_feedback_pct}% ({l.seller_feedback_count})  {l.url}")


def print_result(res):
    print(f"\n{res.mode.upper()}: \"{res.keyword}\"  -  {res.scanned} scanned, {len(res.listings)} kept, lowest total first")
    if res.mode == "parts":
        for l in res.listings:
            _row(l)
    else:
        for g, label in LABEL.items():
            rows = [l for l in res.listings if l.verdict == g]
            if rows or g != "auction":
                print(f"\n  == {label} ({len(rows)}) ==")
            for l in rows:
                _row(l, True)
    if res.skipped:
        print("\n  Skipped: " + ", ".join(f"{k} {v}" for k, v in res.skipped.most_common()))
    for e in res.errors:
        print(f"  ERROR: {e}")


def print_compare(c, cfg):
    from .plan import counted
    from .serialize import headline
    print(headline(c))
    for p in c.picks:
        print(f"\n{p.role}: {p.gpu} {'parts build' if p.kind == 'parts' else 'prebuilt'}  ${p.total:,.2f}  "
              f"(${p.total * (1 + cfg['location']['tax_rate']):,.2f} with est. tax)\n  {p.why}")
        for l in (p.build.items if p.build else [p.listing]):
            print(f"    {l.category:<12} ${l.total:>9,.2f}  {l.condition:<24} {l.title[:70]}\n{'':17}{l.url}")
        for n in (p.build.notes if p.build else p.listing.notes):
            print(f"    - {n}")
    for s in c.same_gpu:
        print(f"\nSame {s['gpu']}: prebuilt ${s['prebuilt']:,.2f}, parts ${s['parts']:,.2f}")
    if c.missing:
        print("No usable listings for: " + ", ".join(c.missing))


def report_html(ui: str, payload: dict) -> str:
    """The app's screen with results embedded. '<' is escaped so listing text can't end the script."""
    data = json.dumps(payload).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return ui.replace("<script>", f"<script>window.__REPORT={data};</script>\n<script>", 1)
