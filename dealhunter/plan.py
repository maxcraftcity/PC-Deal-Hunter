"""Work out what to search for from the target, so every setting changes the searches."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Term:
    category: str
    keyword: str
    price: tuple[int, int]
    limit: int = 6


def tax_mult(cfg: dict) -> float:
    return 1 + cfg["location"]["tax_rate"]


def counted(total: float, cfg: dict) -> float:
    """What a price + shipping total counts as against the budget."""
    return round(total * tax_mult(cfg), 2) if cfg["target"].get("include_tax", True) else total


def cap(cfg: dict) -> float:
    """Largest price + shipping total that stays within the budget."""
    b = cfg["target"]["budget_usd"]
    return b / tax_mult(cfg) if cfg["target"].get("include_tax", True) else b


def short(name: str) -> str:
    return re.sub(r"^(GeForce|Radeon)\s+|\s+\d+GB$", "", name)


BRAND_NAMES = {"nvidia": "NVIDIA", "amd": "AMD"}


def gpu_brand(name: str | None) -> str:
    """'GeForce RTX 5080' or 'RTX 5080' -> 'nvidia'; 'Radeon RX 9070' or 'RX 9070' -> 'amd'."""
    n = (name or "").strip().lower()
    return "nvidia" if re.match(r"(geforce|rtx|gtx)\b", n) else "amd" if re.match(r"(radeon|rx)\b", n) else ""


def gpu_brands(cfg: dict) -> list[str]:
    return list(cfg["requirements"].get("gpu_brands") or BRAND_NAMES)


def brand_ok(name: str | None, cfg: dict) -> bool:
    return gpu_brand(name) in gpu_brands(cfg)


def gpu_targets(cfg: dict) -> list[dict]:
    t = cfg["target"]
    out = [dict(s, key=k) for k, s in cfg["gpu_table"].items()
           if not s.get("older") and s["perf"] >= t["min_gpu_perf"] and s["vram_gb"] >= t["min_gpu_vram_gb"]
           and brand_ok(s["name"], cfg)]
    return sorted(out, key=lambda s: s["perf"])


def _sizes(need: float, options: tuple) -> list:
    fit = [o for o in options if o >= need * 0.93]
    return fit[:2] or [options[-1]]


def part_terms(cfg: dict) -> list[Term]:
    t = cfg["target"]
    budget = t["budget_usd"]
    out = [Term("gpu", short(g["name"]), (200, max(300, int(budget * 0.8))), 3) for g in gpu_targets(cfg)]
    out += [Term("cpu", c["name"], (60, 600), 2) for c in cfg["cpu_table"].values()
            if c["socket"] == cfg["requirements"]["preferred_socket"]]
    out += [Term("motherboard", f"{c} motherboard", (60, 400), 6) for c in ("B650", "B850", "X670", "X870")]
    for gb in _sizes(t["ram_gb"], (16, 32, 48, 64, 96, 128, 192)):
        out.append(Term("ram", f"DDR5 {gb}GB 2x{gb // 2}GB", (gb, max(300, gb * 25)), 8))
    for tb in _sizes(t["storage_tb"], (0.5, 1, 2, 4, 8)):
        label = "500GB" if tb < 1 else f"{tb:g}TB"
        for gen in ("Gen4", "PCIe 4.0"):
            out.append(Term("ssd", f"{label} NVMe {gen}", (int(30 * max(tb, 1)), int(400 * max(tb, 1))), 5))
    for w in (850, 1000, 1200) if budget > 2200 else (850, 1000):
        out.append(Term("psu", f"{w}W Gold power supply", (50, 400), 6))
    out.append(Term("case", "ATX mid tower case", (30, 250), 8))
    out += [Term("cooler", k, (15, 250), 6) for k in ("AM5 CPU tower cooler", "AM5 CPU air cooler", "240mm AIO AM5 cooler")]
    return out


def prebuilt_terms(cfg: dict) -> list[Term]:
    t = cfg["target"]
    price = (400, int(t["budget_usd"] * (1 + t["near_over_budget_pct"] / 100)))
    words = []
    for g in gpu_targets(cfg):
        s = short(g["name"])
        # "7800 XT" also finds "RX7800XT"; a bare "5080" would also find old office PCs, so NVIDIA keeps "RTX".
        words.append(s if s.startswith("RTX") else re.sub(r"^RX ", "", s))
    words = [w for w in words if not any(o != w and w.startswith(o + " ") for o in words)]     # "9070" already finds "9070 XT"
    return [Term("prebuilt", w, price, 25) for w in words]
