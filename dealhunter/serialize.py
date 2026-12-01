"""Plain-data versions of results, for the window, the web page and saved files."""
from __future__ import annotations

from dataclasses import fields

from .report import spec_text
from .search import Comparison, Result

_HIDE = {"detail", "specs", "seller_id"}


def listing_json(l) -> dict:
    d = {f.name: getattr(l, f.name) for f in fields(l) if f.name not in _HIDE}
    d["total"] = l.total
    if l.category == "prebuilt":
        d["spec_text"] = spec_text(l.specs)
        d["specs"] = {k: l.specs.get(k) for k in ("gpu", "cpu", "ram_gb", "storage_tb", "windows", "wifi")}
    else:
        d["spec_text"] = l.model_name or ""
        d["perf"] = l.specs.get("perf") or l.perf
    return d


def build_json(b) -> dict | None:
    return b and {"name": b.name, "total": b.total, "perf": b.perf, "items": [listing_json(l) for l in b.items], "notes": b.notes}


def search_json(r: Result) -> dict:
    return {"mode": r.mode, "keyword": r.keyword, "category": r.category, "scanned": r.scanned,
            "listings": [listing_json(l) for l in r.listings], "skipped": dict(r.skipped.most_common()), "errors": r.errors}


def compare_json(c: Comparison, settings: dict, when: str, change: dict | None = None) -> dict:
    return {"when": when, "settings": settings, "headline": headline(c), "change": change or {},
            "picks": [{"role": p.role, "kind": p.kind, "gpu": p.gpu, "perf": p.perf, "total": p.total, "why": p.why,
                       "build": build_json(p.build), "listing": listing_json(p.listing) if p.listing else None} for p in c.picks],
            "builds": [{"gpu": b.gpu.model_name, "perf": b.perf, "total": b.total, "url": b.gpu.url, "condition": b.gpu.condition,
                        "gpu_total": b.gpu.total} for b in c.builds],
            "same_gpu": c.same_gpu, "over": build_json(c.cheapest_over), "cheapest": build_json(min(c.builds, key=lambda b: b.total) if c.builds else None),
            "prebuilts": [listing_json(l) for l in c.prebuilts], "missing": c.missing, "errors": c.errors, "searches": len(c.searches), "calls": c.calls}


def headline(c: Comparison) -> str:
    if c.picks:
        p = c.picks[0]
        what = f"an {p.gpu}" if p.gpu[0] in "R" else f"a {p.gpu}"
        return f"Best value: {what} " + ("parts build" if p.kind == "parts" else "prebuilt") + f" at ${p.total:,.2f} (price + shipping)"
    if c.cheapest_over:
        return f"Nothing fits your budget. The cheapest parts build is ${c.cheapest_over.total:,.2f}"
    return "Nothing met your target this time"
