"""The two search modes, plus the parts-vs-prebuilt comparison."""
from __future__ import annotations

import heapq
import re
import statistics
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import plan
from .catalog import accessory, identify, keyword_match, match_table
from .compat import meets_requirements
from .ebay import Cancelled, EbayClient, EbayDown, EbayError
from .filters import allowed_conditions, bad_text, says_used, seller_ok
from .models import CATEGORIES, Listing
from .optimizer import Build, fastest_under, ladder
from .prebuilt import complete, gpu_entry, judge, parse_specs

GPU_WORDS, CPU_WORDS = {"rtx", "rx", "radeon", "geforce"}, {"ryzen", "core", "ultra"}
# Wide limits for free-form searches; comparisons use tighter ones from plan.py.
PRICE_FLOOR = {"gpu": 40, "cpu": 25, "motherboard": 40, "ram": 15, "ssd": 15, "psu": 25, "case": 25, "cooler": 10}


@dataclass
class Result:
    mode: str
    keyword: str
    category: str = ""
    listings: list[Listing] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    scanned: int = 0
    lookups: int = 0
    errors: list[str] = field(default_factory=list)


def guess_category(keyword: str, cfg: dict) -> str | None:
    k = " " + re.sub(r"\s+", " ", keyword.lower().replace("cooler master", "coolermaster")) + " "
    def has(*words):
        return any(re.search(rf"(?<![a-z0-9]){w}(?![a-z])", k) for w in words)
    if has("arc", r"b5[78]0"):
        return "gpu"
    if has("power supply", "psu", r"rm\d{3,4}\w*", r"\d{3,4}\s*w", "watts?") and not has("cooler"):
        return "psu"
    if has("motherboard", "mobo", "mainboard", r"[abxzh]\d{3}[eim]?(?:-\w+)?", "aorus elite", "tomahawk") and not has("case", "cooler"):
        return "motherboard"
    if has("case", "chassis", r"master(?:box|case)\w*", "mid tower", "mid-tower", "full tower", "4000d", "5000d", r"h[579] (?:flow|elite)", "lancool", "o11", "meshify", "pop air"):
        return "case"
    if has("cooler", "aio", "heatsink", "peerless assassin", "phantom spirit", r"hyper 212", r"nh-\w+", r"ak\d{3}") :
        return "cooler"
    if has("ssd", "nvme", "m.2", "990 pro", "980 pro", "990 evo", r"sn\d{3,4}x?", r"t[57]\d\d", "p3 plus", "kc3000", "firecuda"):
        return "ssd"
    if match_table(keyword, cfg["gpu_table"], GPU_WORDS) or has("rtx", "gtx", "rx", "radeon", "geforce", r"rtx\d{4}", r"rx\d{4}", "arc", r"b5[78]0", "graphics card", "video card", "gpu") \
            or re.search(r"\b\d{4}\s*(ti|super|xt|xtx|gre)\b", k):
        return "gpu"
    if match_table(keyword, cfg["cpu_table"], CPU_WORDS) or has("ryzen", "cpu", "processor", r"i[3579]", r"i[3579]-?\d{4,5}\w*", "core ultra", "threadripper", r"\d{4}x3d", r"\d{4}x"):
        return "cpu"
    if has(r"ddr\d", "ram", "memory", "dimm", "trident", "vengeance", "ripjaws", "flare x5", "fury beast"):
        return "ram"
    return None


def to_listing(it: dict, category: str) -> tuple[Listing | None, str]:
    try:
        buying = it.get("buyingOptions") or []
        auction = "AUCTION" in buying and "FIXED_PRICE" not in buying
        money = (it.get("currentBidPrice") if auction else None) or it.get("price") or {}
        if not money.get("value"):
            return None, "no price"
        if money.get("currency", "USD") != "USD":
            return None, "not priced in US dollars"
        ships = [float(o["shippingCost"]["value"]) for o in it.get("shippingOptions") or []
                 if (o.get("shippingCost") or {}).get("value") is not None]
        if it.get("itemGroupType") == "SELLER_DEFINED_VARIATIONS":
            return None, "several options at different prices"
        s = it.get("seller") or {}
        pct = s.get("feedbackPercentage")
        url = (it.get("itemWebUrl") or "").split("?")[0]
        return Listing(category=category, title=str(it.get("title") or ""), price=float(money["value"]), shipping=min(ships, default=0.0),
                       shipping_known=bool(ships), url=url, item_id=str(it.get("itemId") or ""),
                       condition=it.get("condition") or "", condition_id=str(it.get("conditionId") or ""),
                       seller=s.get("username") or "", seller_feedback_pct=float(pct) if pct else None,
                       seller_feedback_count=int(s["feedbackScore"]) if s.get("feedbackScore") is not None else None, auction=auction,
                       bids=it.get("bidCount"), ends=it.get("itemEndDate"),
                       fetched_at=datetime.now(timezone.utc).isoformat(timespec="seconds")), ""
    except (TypeError, ValueError, KeyError, AttributeError):
        return None, "unreadable listing"


def aspects(d: dict | None) -> dict[str, str]:
    return {str(a.get("name", "")): str(a.get("value", "")) for a in (d or {}).get("localizedAspects") or []}


def _common(api, cfg, res: Result, keyword, category, price, conds, auctions, relevant):
    """Yield listings that pass the cheap checks, lowest total first."""
    rows, seen, groups = [], set(), {}
    try:
        for it in api.search(keyword, category, conds, price, auctions, cfg["search"]["pages"]):
            if not isinstance(it, dict) or it.get("itemId") in seen:
                continue
            seen.add(it.get("itemId"))
            res.scanned += 1
            if category == "prebuilt" and it.get("itemGroupType") == "SELLER_DEFINED_VARIATIONS":
                m = re.search(r"item_group_id=(\d+)", it.get("itemGroupHref") or "")
                if m:
                    groups.setdefault(m.group(1), it)
                continue
            l, why = to_listing(it, category)
            if not l:
                res.skipped[why] += 1
            elif l.condition_id not in conds:
                res.skipped["condition not allowed"] += 1
            elif not seller_ok(l, cfg):
                res.skipped["seller below your feedback rules"] += 1
            elif bad_text(l, cfg):
                res.skipped["title suggests a problem"] += 1
            else:
                rows.append(l)
        rows += _expand_groups(api, cfg, res, groups, conds)
    except EbayDown:
        raise
    except EbayError as e:
        res.errors.append(f"{keyword}: {e}")
    # Priority queue on the real total. Unknown shipping is looked up (only for relevant
    # listings) and the listing re-queued, so results stay in true total order.
    heap = [(l.total, i, l) for i, l in enumerate(rows)]
    heapq.heapify(heap)
    while heap:
        _, i, l = heapq.heappop(heap)
        why = relevant(l)
        if why:
            res.skipped[why] += 1
            continue
        if l.shipping_known:
            yield l
            continue
        if not _detail(api, cfg, res, l):
            continue
        costs = []
        for o in l.detail.get("shippingOptions") or []:
            try:
                costs.append(float(o["shippingCost"]["value"]))
            except (KeyError, TypeError, ValueError):
                pass
        if not costs:
            res.skipped["pickup only"] += 1
            continue
        l.shipping, l.shipping_known = min(costs), True
        heapq.heappush(heap, (l.total, i, l))


def _expand_groups(api, cfg, res, groups: dict, conds) -> list[Listing]:
    """Turn configurable listings into one Listing per option, with that option's own price."""
    out = []
    for n, (gid, it) in enumerate(groups.items()):
        if n >= cfg["prebuilt"]["max_option_listings"]:
            res.skipped["configurable listings not opened (limit reached)"] += 1
            continue
        try:
            d = api.group(gid)
        except EbayDown:
            raise
        except EbayError:
            res.skipped["item details unavailable"] += 1
            continue
        items = [x for x in d.get("items") or [] if isinstance(x, dict)]
        asp = [aspects(x) for x in items]
        varying = [k for k in dict.fromkeys(k for a in asp for k in a) if len({a.get(k) for a in asp}) > 1]
        desc = " ".join(str(c.get("description") or "") for c in d.get("commonDescriptions") or [])
        s = it.get("seller") or {}
        for x, a in zip(items, asp):
            # Option rows repeat the seller without full feedback, so use the search result's.
            l, _ = to_listing(dict(x, itemGroupType=None, buyingOptions=["FIXED_PRICE"], seller=s,
                                   conditionId=x.get("conditionId") or it.get("conditionId"),
                                   condition=x.get("condition") or it.get("condition")), "prebuilt")
            opts = {k: a[k] for k in varying if a.get(k)}
            if not l or not opts or not l.shipping_known or not still_available(x):
                continue
            parts = l.item_id.split("|")
            l.url = f"https://www.ebay.com/itm/{gid}" + (f"?var={parts[2]}" if len(parts) == 3 else "")
            l.group, l.option = gid, ", ".join(opts.values())
            l.detail = dict(x, description=desc, _options=opts)
            res.scanned += 1
            if l.condition_id not in conds:
                res.skipped["condition not allowed"] += 1
            elif not seller_ok(l, cfg):
                res.skipped["seller below your feedback rules"] += 1
            elif bad_text(l, cfg, l.detail):
                res.skipped["option without a GPU, or a problem in the text"] += 1
            else:
                out.append(l)
    return out


def _detail(api, cfg, res, l) -> dict | None:
    """getItem, once per listing. None if unavailable or over the lookup limit."""
    if l.detail is None:
        if res.lookups >= cfg["search"]["max_detail_lookups"]:
            res.skipped["not checked (lookup limit reached)"] += 1
            return None
        res.lookups += 1
        try:
            l.detail = api.item(l.item_id)
        except EbayDown:
            raise
        except EbayError as e:
            res.skipped["item details unavailable"] += 1
            if res.skipped["item details unavailable"] == 3:      # a pattern, not a one-off: say so
                res.errors.append(f"{res.keyword}: some listings couldn't be opened ({e})")
    return l.detail


def still_available(d: dict) -> bool:
    av = (d.get("estimatedAvailabilities") or [{}])[0] or {}
    return av.get("estimatedAvailabilityStatus") in (None, "IN_STOCK", "LIMITED_STOCK")


def search_parts(api: EbayClient, cfg: dict, keyword: str, category: str, plain_used=None, auctions=False,
                 limit: int | None = None, build_ready=False, price: tuple | None = None, new_only=False, model_key: str | None = None) -> Result:
    """build_ready: keep only parts that satisfy the build requirements, fully checked (used by compare).
    new_only: new listings only. model_key: only listings identified as this exact model (used by watches)."""
    res = Result("parts", keyword, category)
    limit = limit or cfg["search"]["max_results"]
    conds = ["1000"] if new_only or category in cfg["parts"]["new_only"] else allowed_conditions(cfg, plain_used)
    want = model_key or {"gpu": match_table(keyword, cfg["gpu_table"], GPU_WORDS),
                         "cpu": match_table(keyword, cfg["cpu_table"], CPU_WORDS)}.get(category)
    if not price:
        price = (200 if category == "gpu" and want else PRICE_FLOOR[category], 6000)

    def know(l, details=None):
        ident = identify(category, l.title, cfg, details)
        if ident:
            l.model_key, l.model_name, l.specs = ident
            l.perf = l.specs.get("perf")
        return bool(ident)

    def relevant(l):
        known = know(l)
        if want:
            if not known:
                return "not clearly this kind of part"
            if l.model_key != want:
                return "different model"
        elif not build_ready:
            # Free-form search: the words you typed must be in the title.
            if accessory(category, l.title):
                return "accessory or whole computer"
            if not keyword_match(keyword, l.title):
                return "title doesn't match your search"
        elif not known:
            return "not clearly this kind of part"
        if known and not build_ready and not keyword_match(keyword, l.title) and not want:
            return "title doesn't match your search"
        if l.is_used and category == "ram" and not (l.specs.get("brand") or any(b.lower() in l.title.lower() for b in cfg["parts"]["used_ram_brands"])):
            return "used RAM without a lifetime-warranty brand"
        if build_ready and category != "motherboard" and not meets_requirements(category, l.specs, cfg)[0]:
            return "doesn't meet your build requirements"
        return None

    for l in _common(api, cfg, res, keyword, category, price, conds, auctions, relevant):
        if len(res.listings) >= limit:
            break
        if l.is_used or build_ready or category == "motherboard":
            d = _detail(api, cfg, res, l)
            if not d:
                continue
            if not still_available(d):
                res.skipped["sold or out of stock"] += 1
                continue
            if bad_text(l, cfg, d):
                res.skipped["description suggests a problem"] += 1
                continue
            if not l.is_used and says_used(d):
                if category in cfg["parts"]["new_only"]:
                    res.skipped["sold as new but described as used"] += 1
                    continue
                l.notes.append("Sold as new, but the description mentions used items.")
            if build_ready or l.model_key:
                if not know(l, aspects(d)) and build_ready:
                    res.skipped["item specifics show a different part"] += 1
                    continue
            if build_ready and not meets_requirements(category, l.specs, cfg)[0]:
                res.skipped["doesn't meet your build requirements"] += 1
                continue
        res.listings.append(l)
    return res


def _rank(l: Listing):
    return (len(l.reasons), l.total)


def _prebuilt_check(cfg):
    def relevant(l):
        l.perf = None
        options = (l.detail or {}).get("_options") if l.option else None
        l.specs, l.notes = parse_specs(l.title, cfg["gpu_table"], l.detail, options)
        judge(l, cfg)
        if l.option:
            e = gpu_entry(l.specs["gpu"], cfg["gpu_table"])
            if not e or e["perf"] < cfg["target"]["min_gpu_perf"]:
                return "option without a fast enough GPU"
        return "below your target" if l.verdict == "below" else None
    return relevant


def search_prebuilt(api: EbayClient, cfg: dict, keyword: str, plain_used=None, auctions=False,
                    limit: int | None = None, price: tuple | None = None, verify_near=True) -> Result:
    """verify_near: also open each near miss (compare does this only for the ones it shows)."""
    res = Result("prebuilt", keyword, "prebuilt")
    limit = limit or cfg["search"]["max_results"]
    t = cfg["target"]
    price = price or (300, int(t["budget_usd"] * (1 + t["near_over_budget_pct"] / 100)))

    relevant = _prebuilt_check(cfg)
    for l in _common(api, cfg, res, keyword, "prebuilt", price, allowed_conditions(cfg, plain_used), auctions, relevant):
        if sum(x.verdict == "meets" for x in res.listings) >= limit:
            break
        if not l.option and (l.is_used or not complete(l.specs) or l.verdict == "meets"):     # matches are always verified
            if not _verify(api, cfg, res, l, relevant):
                continue
        res.listings.append(l)
    res.listings = _pick(res.listings, cfg, limit)
    kept = []
    for l in res.listings:
        if verify_near and l.verdict == "near" and l.detail is None and not _verify(api, cfg, res, l, relevant):
            continue                          # near misses that will be shown are verified too
        kept.append(l)
    res.listings = kept
    return res


def _verify(api, cfg, res, l, relevant) -> bool:
    d = _detail(api, cfg, res, l)
    if not d:
        return False
    if not still_available(d):
        res.skipped["sold or out of stock"] += 1
        return False
    if bad_text(l, cfg, d):
        res.skipped["description suggests a problem"] += 1
        return False
    why = relevant(l)
    if why:
        res.skipped[why] += 1
        return False
    return True


def _pick(ls: list[Listing], cfg: dict, limit: int) -> list[Listing]:
    """Matches by price; near misses by how close they are. At most a couple of options per listing."""
    out = []
    for v in ("meets", "near", "unverified", "auction"):
        per, n = Counter(), 0
        for l in sorted((x for x in ls if x.verdict == v), key=(lambda x: x.total) if v in ("meets", "auction") else _rank):
            if l.group:
                per[l.group] += 1
                if per[l.group] > cfg["prebuilt"]["max_options_per_listing"]:
                    continue
            n += 1
            if n <= limit:
                out.append(l)
    return out


# -- Comparison ---------------------------------------------------------
@dataclass
class Pick:
    role: str
    kind: str                 # "parts" or "prebuilt"
    gpu: str
    perf: int
    total: float
    why: str
    build: Build | None = None
    listing: Listing | None = None


@dataclass
class Comparison:
    builds: list[Build]
    fastest_build: Build | None
    prebuilts: list[Listing]
    missing: list[str]
    searches: list[Result]
    picks: list[Pick]
    same_gpu: list[dict]
    cheapest_over: Build | None = None       # cheapest build when nothing fits the budget
    calls: int = 0

    @property
    def meeting(self):
        return [l for l in self.prebuilts if l.verdict == "meets"]

    @property
    def errors(self):
        return [e for r in self.searches for e in r.errors]


def flag_prices(parts: list[Listing], cfg: dict) -> None:
    """Mark listings far below the usual price for the same model in this run."""
    by = defaultdict(list)
    for l in parts:
        if l.model_key:
            by[l.model_key].append(l.total)
    for l in parts:
        prices = by.get(l.model_key, [])
        if len(prices) >= 4:
            med = statistics.median(prices)
            if l.total < med * cfg["parts"]["scam_below_median"]:
                l.flag = "scam"
            elif l.total < med * cfg["parts"]["check_below_median"]:
                l.flag = "check"
    gpu = [l for l in parts if l.category == "gpu" and l.perf]
    if len(gpu) >= 6:                         # far too cheap for its speed: an accessory, a fake or a typo
        per = statistics.median(l.total / l.perf for l in gpu)
        for l in gpu:
            if l.total / l.perf < per * 0.5:
                l.flag = "scam"
    ssd = [l for l in parts if l.category == "ssd"]
    if ssd:                                   # impossible price per TB
        per = statistics.median(l.total / l.specs["capacity_tb"] for l in ssd)
        for l in ssd:
            if l.total / l.specs["capacity_tb"] < per * 0.3:
                l.flag = "scam"


def choose(builds: list[Build], fastest: Build | None, meeting: list[Listing], cfg: dict) -> tuple[list[Pick], list[dict]]:
    """Cheapest, best value (cost per unit of GPU speed) and fastest, across parts and prebuilts."""
    budget = plan.cap(cfg)
    table = cfg["gpu_table"]
    cands = [Pick("", "parts", plan.short(b.gpu.model_name), b.perf, b.total, "", build=b) for b in builds if b.total < budget]
    cands += [Pick("", "prebuilt", l.specs["gpu"], l.perf or gpu_entry(l.specs["gpu"], table)["perf"], l.total, "", listing=l) for l in meeting]
    same = []
    for g in dict.fromkeys(c.gpu for c in cands if c.kind == "prebuilt"):
        p = min((b.total for b in builds if plan.short(b.gpu.model_name) == g), default=None)
        q = min(c.total for c in cands if c.kind == "prebuilt" and c.gpu == g)
        if p is not None:
            same.append({"gpu": g, "parts": p, "prebuilt": q})
    if not cands:
        return [], same
    cands.sort(key=lambda c: (c.total, -c.perf))
    cheap = cands[0]
    best = min(cands, key=lambda c: c.total / c.perf)
    floor = best.total / best.perf
    value = next(c for c in cands if c.total / c.perf <= floor * 1.03)      # cheaper and within 3% is as good
    top = max(c.perf for c in cands)
    quick = min((c for c in cands if c.perf >= top), key=lambda c: c.total)
    if fastest and quick.kind == "parts" and fastest.perf >= top * 0.96:
        quick = Pick("", "parts", plan.short(fastest.gpu.model_name), fastest.perf, fastest.total, "", build=fastest)

    def faster(a, b):
        return f"{(a.perf / b.perf - 1) * 100:.0f}% faster graphics card"
    cheap_why = "The lowest total that meets your target."
    if value is cheap:
        value_why = "The lowest total, and the most graphics speed for the money."
    else:
        value_why = f"${value.total - cheap.total:,.0f} more than the cheapest for a {faster(value, cheap)}. The most graphics speed for the money."
    quick_why = ("The fastest graphics card that fits your budget." if quick.perf <= value.perf
                 else f"${quick.total - value.total:,.0f} more than the best value for a {faster(quick, value)}.")
    out = [Pick("Best value", value.kind, value.gpu, value.perf, value.total, value_why, value.build, value.listing)]
    if cheap is not value:
        out.append(Pick("Cheapest", cheap.kind, cheap.gpu, cheap.perf, cheap.total, cheap_why, cheap.build, cheap.listing))
    same_thing = quick.kind == value.kind and quick.gpu == value.gpu and abs(quick.total - value.total) < 0.01
    if not same_thing:
        out.append(Pick("Fastest", quick.kind, quick.gpu, quick.perf, quick.total, quick_why, quick.build, quick.listing))
    return out, same


def compare(api, cfg, plain_used=None, progress=lambda done, total, text: None) -> Comparison:
    parts_plan, pre_plan = plan.part_terms(cfg), plan.prebuilt_terms(cfg)
    terms = parts_plan + pre_plan
    api.token()
    for cat in dict.fromkeys(t.category for t in terms):
        api.category_id(cat)                  # fetched once, before the searches run side by side

    def one(t):
        if t.category == "prebuilt":
            return search_prebuilt(api, cfg, t.keyword, plain_used, limit=t.limit, price=t.price, verify_near=False)
        return search_parts(api, cfg, t.keyword, t.category, plain_used, limit=t.limit, build_ready=True, price=t.price)

    results: dict[int, Result] = {}
    progress(0, len(terms), "Starting")
    pool = ThreadPoolExecutor(cfg["search"].get("workers", 5))
    try:
        futures = {pool.submit(one, t): i for i, t in enumerate(terms)}
        for f in as_completed(futures):
            i = futures[f]
            results[i] = f.result()
            progress(len(results), len(terms), f"Checked {terms[i].keyword}")
            if api.cancelled():
                raise Cancelled
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()
    searches = [results[i] for i in range(len(terms))]
    progress(len(terms), len(terms), "Picking the best builds")
    parts, pre = {}, {}
    for r in searches:
        (pre if r.mode == "prebuilt" else parts).update({l.item_id: l for l in r.listings})
    allp = list(parts.values())
    flag_prices(allp, cfg)
    builds, c = ladder(allp, cfg)
    budget = plan.cap(cfg)
    fastest = fastest_under(builds, c, cfg, budget)
    prebuilts, check, extra = [], _prebuilt_check(cfg), Result("prebuilt", "near misses")
    for l in _pick(list(pre.values()), cfg, 40):
        if l.verdict == "near" and l.detail is None:      # near misses that will be shown are opened and re-checked
            if sum(x.verdict == "near" for x in prebuilts) >= 24:
                continue
            progress(len(terms), len(terms), "Double-checking near misses")
            if not _verify(api, cfg, extra, l, check):
                continue
        prebuilts.append(l)
    prebuilts = _pick(prebuilts, cfg, 40)
    meeting = [l for l in prebuilts if l.verdict == "meets"]
    picks, same = choose(builds, fastest, meeting, cfg)
    if api.cancelled():
        raise Cancelled
    over = None
    if builds and not any(b.total < budget for b in builds):
        over = min(builds, key=lambda b: b.total)
    missing = [cat for cat in CATEGORIES if not any(l.category == cat for l in allp)]
    return Comparison(builds, fastest, prebuilts, missing, searches, picks, same, over, api.calls)
