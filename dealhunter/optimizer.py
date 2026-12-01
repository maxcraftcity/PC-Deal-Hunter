"""Pick compatible parts builds.

For each GPU: the cheapest complete build, and the best way to spend a budget (per the brief:
2TB storage first, then a better PSU, then more RAM). CPU, case and cooler carry no score, so the
cheapest compatible ones are used ("don't overspend on the CPU").
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .catalog import RATINGS
from .compat import BASE_SYSTEM_W, check_build, meets_requirements
from .models import Listing

SLOTS = ["gpu", "cpu", "motherboard", "ram", "ssd", "psu", "case", "cooler"]


@dataclass
class Build:
    name: str
    parts: dict[str, Listing | None]
    total: float
    notes: list[str] = field(default_factory=list)

    @property
    def items(self) -> list[Listing]:
        return [self.parts[s] for s in SLOTS if self.parts.get(s)]

    @property
    def gpu(self) -> Listing:
        return self.parts["gpu"]

    @property
    def perf(self) -> int:
        return self.gpu.specs["perf"]


def _psu_score(s):
    rating = (s.get("rating") or "").lower()
    return (int(bool(s.get("atx3") and s.get("12v_2x6"))), RATINGS.index(rating) if rating in RATINGS else 0, int(s.get("watts", 0) >= 1000))


def _ram_pref(s, cfg):
    r = cfg["requirements"]
    lo, hi = r["ram_preferred_cl_range"]
    return int((s.get("speed") or 0) >= r["ram_preferred_speed_mts"] and s.get("cl") is not None and lo <= s["cl"] <= hi)


def _cheapest_per(items, keyfn, n=1):
    groups = defaultdict(list)
    for l in items:
        groups[keyfn(l)].append(l)
    return sorted((l for g in groups.values() for l in sorted(g, key=lambda l: l.total)[:n]), key=lambda l: l.total)


def candidates(listings: list[Listing], cfg: dict) -> dict[str, list[Listing]]:
    """Usable listings per slot. Only exact duplicates of a role are pruned, so no minimum is lost."""
    by = defaultdict(list)
    for l in listings:
        if not l.auction and l.total > 0 and l.flag != "scam" and meets_requirements(l.category, l.specs, cfg)[0]:
            by[l.category].append(l)
    return {
        "gpu": _cheapest_per(by["gpu"], lambda l: (l.model_key, l.specs.get("length_mm")), 2),
        "cpu": _cheapest_per(by["cpu"], lambda l: (l.model_key, l.specs.get("includes_cooler"))),
        "motherboard": _cheapest_per(by["motherboard"], lambda l: (l.specs["socket"], l.specs["form_factor"]), 2),
        "ram": _cheapest_per(by["ram"], lambda l: (min(l.specs["total_gb"], 64), _ram_pref(l.specs, cfg))),
        "ssd": _cheapest_per(by["ssd"], lambda l: min(l.specs["capacity_tb"], 2)),
        "psu": _cheapest_per(by["psu"], lambda l: (_psu_score(l.specs), l.specs["watts"])),
        "case": _cheapest_per(by["case"], lambda l: (l.specs["max_board"], l.specs.get("max_gpu_mm"), l.specs.get("max_cooler_mm"))),
        "cooler": _cheapest_per(by["cooler"], lambda l: (l.specs.get("max_w"), l.specs.get("height_mm"), l.specs.get("type"))),
    }


def _platforms(c, gpu, cfg):
    """Cheapest (cpu, board, case, cooler) for this GPU, per CPU."""
    req, out = cfg["requirements"], []
    for cpu in c["cpu"]:
        best = None
        extra = 0 if cpu.specs["socket"] == req["preferred_socket"] else req.get("intel_must_win_by_usd", 0)
        coolers = [x for x in c["cooler"] if x.specs.get("max_w", 0) >= cpu.specs["ppt_w"]]
        for board in c["motherboard"]:
            if board.specs["socket"] != cpu.specs["socket"]:
                continue
            for case in c["case"]:
                if board.specs["form_factor"] not in case.specs["supports"]:
                    continue
                lim, length = case.specs.get("max_gpu_mm"), gpu.specs.get("length_mm")
                if lim and length and length > lim:
                    continue
                if cpu.specs.get("includes_cooler"):
                    cooler = None
                else:
                    ch = case.specs.get("max_cooler_mm")
                    cooler = next((x for x in coolers if not (ch and x.specs.get("height_mm") and x.specs["height_mm"] > ch)), None)
                    if cooler is None:
                        continue
                cost = cpu.total + board.total + case.total + (cooler.total if cooler else 0)
                if best is None or cost + extra < best[0]:
                    best = (cost + extra, cost, cpu, board, case, cooler)
        if best:
            out.append(best)
    return sorted(out, key=lambda b: b[0])


def _make(name, gpu, plat, psu, ssd, ram, cfg) -> Build | None:
    _, _, cpu, board, case, cooler = plat
    parts = dict(gpu=gpu, cpu=cpu, motherboard=board, ram=ram, ssd=ssd, psu=psu, case=case, cooler=cooler)
    if check_build(parts, cfg):
        return None
    b = Build(name, parts, round(sum(l.total for l in parts.values() if l), 2))
    b.notes = build_notes(b, cfg)
    return b


def _min_watts(gpu, cpu, cfg):
    return (cpu.specs["ppt_w"] + gpu.specs["tbp_w"] + BASE_SYSTEM_W) * cfg["requirements"]["psu_headroom_factor"]


def cheapest_for(gpu: Listing, c: dict, cfg: dict, name="") -> Build | None:
    best = None
    for plat in _platforms(c, gpu, cfg):
        psu = next((p for p in c["psu"] if p.specs["watts"] >= _min_watts(gpu, plat[2], cfg)), None)
        ram = next((r for r in c["ram"] if r.specs["sticks"] <= (plat[3].specs.get("dimm_slots") or 4)), None)
        if not psu or not ram or not c["ssd"]:
            continue
        key = plat[0] + psu.total
        if best is None or key < best[0]:
            best = (key, plat, psu, ram)
    return best and _make(name, gpu, best[1], best[2], c["ssd"][0], best[3], cfg)


def upgrade_for(gpu: Listing, c: dict, cfg: dict, budget: float, name="") -> Build | None:
    """Most storage (to 2TB), then PSU, then RAM, that fits under the budget with this GPU."""
    plats = _platforms(c, gpu, cfg)
    best, caps = None, cfg["parts"]["upgrade_caps"]
    def ok(kind, l):
        return l.total <= c[kind][0].total + caps[kind]
    for psu in c["psu"]:
        if not ok("psu", psu) and psu.specs["watts"] >= 1000 and any(p.specs["watts"] >= psu.specs["watts"] and p.total < psu.total for p in c["psu"]):
            continue
        plat = next((p for p in plats if psu.specs["watts"] >= _min_watts(gpu, p[2], cfg)), None)
        if not plat:
            continue
        for ssd in (x for x in c["ssd"] if ok("ssd", x)):
            for ram in (x for x in c["ram"] if ok("ram", x)):
                total = round(gpu.total + plat[1] + psu.total + ssd.total + ram.total, 2)
                if total >= budget:
                    continue
                key = (min(ssd.specs["capacity_tb"], 2), _psu_score(psu.specs), min(ram.specs["total_gb"], 64), _ram_pref(ram.specs, cfg), -total)
                if best is None or key > best[0]:
                    best = (key, plat, psu, ssd, ram)
    return best and _make(name, gpu, *best[1:], cfg)


def ladder(listings: list[Listing], cfg: dict) -> tuple[list[Build], dict]:
    """The cheapest complete build for every GPU model, slowest GPU first."""
    c, out = candidates(listings, cfg), {}
    for gpu in c["gpu"]:
        b = cheapest_for(gpu, c, cfg, f"{gpu.model_name} build")
        if b and (gpu.model_key not in out or b.total < out[gpu.model_key].total):
            out[gpu.model_key] = b
    return sorted(out.values(), key=lambda b: (b.perf, b.total)), c


def fastest_under(builds: list[Build], c: dict, cfg: dict, budget: float) -> Build | None:
    """Fastest GPU that fits; GPUs within 4% count as tied, so the better-equipped build wins."""
    fit = [b for b in builds if b.total < budget]
    if not fit:
        return None
    top = max(b.perf for b in fit)
    best = None
    for gpu in c["gpu"]:
        if gpu.specs["perf"] < 0.96 * top:
            continue
        b = upgrade_for(gpu, c, cfg, budget)
        if b:
            p = b.parts
            key = (min(p["ssd"].specs["capacity_tb"], 2), _psu_score(p["psu"].specs), min(p["ram"].specs["total_gb"], 64), b.perf, -b.total)
            if best is None or key > best[0]:
                best = (key, b)
    return best and best[1]


def build_notes(b: Build, cfg: dict) -> list[str]:
    """What the app could not check, in plain words."""
    p = {k: (v.specs if v else {}) for k, v in b.parts.items()}
    notes = []
    if b.parts.get("cooler") is None:
        notes.append(f"Uses the cooler the listing says comes with the {b.parts['cpu'].model_name}.")
    if p["motherboard"].get("assumed"):
        notes.append("The motherboard listing doesn't give its M.2 slot count; two or more is usual for this chipset.")
    unknown = []
    if not (p["case"].get("max_gpu_mm") and p["gpu"].get("length_mm")):
        unknown.append("that the graphics card fits the case")
    if b.parts.get("cooler") and not (p["case"].get("max_cooler_mm") and p["cooler"].get("height_mm")):
        unknown.append("that the radiator fits the case" if p["cooler"].get("type") == "AIO" else "that the cooler fits the case")
    if b.parts.get("cooler") and not p["cooler"].get("am5"):
        unknown.append("that the cooler includes an AM5 bracket")
    if p["gpu"].get("nvidia") and not p["psu"].get("12v_2x6"):
        unknown.append("that the power supply has a 12V-2x6 cable (or the card includes an adapter)")
    if unknown:
        notes.append("Check before buying: " + "; ".join(unknown) + ".")
    if p["cpu"].get("zen5") and re_600(p["motherboard"].get("chipset")):
        notes.append("A Ryzen 9000 chip may need a BIOS update on this board; look for one with BIOS Flashback.")
    if not p["motherboard"].get("wifi"):
        notes.append("The motherboard title doesn't mention Wi-Fi, so you may need an adapter or a cable.")
    for l in b.items:
        if l.flag == "check":
            notes.append(f"{l.model_name or l.category} is unusually cheap. Check that listing carefully.")
    if not cfg["target"].get("include_tax", True) and b.total * (1 + cfg["location"]["tax_rate"]) >= cfg["target"]["budget_usd"] > b.total:
        notes.append("Over your budget once estimated sales tax is added.")
    return notes


def re_600(chipset: str | None) -> bool:
    return (chipset or "").upper().startswith(("B650", "X670", "A620"))
