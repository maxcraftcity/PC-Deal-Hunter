"""Part-level requirement checks and build-level compatibility checks."""
from __future__ import annotations

from typing import Any

from . import plan
from .catalog import RATINGS
from .models import Listing

BASE_SYSTEM_W = 100   # board, RAM, SSD, fans, USB


def slot_specs(lst: Listing, slot: str) -> dict[str, Any]:
    return lst.specs


def meets_requirements(slot: str, specs: dict, cfg: dict) -> tuple[bool, str]:
    r = cfg["requirements"]
    if slot == "gpu":
        if specs.get("older"):
            return False, "older than RTX 40 / RX 7000"
        if ("nvidia" if specs.get("nvidia") else "amd") not in plan.gpu_brands(cfg):
            return False, "not a brand you picked"
        if specs.get("vram_gb", 0) < r["min_gpu_vram_gb"]:
            return False, "VRAM below minimum"
        if specs.get("perf", 0) < r["min_gpu_relative_perf"]:
            return False, "below 4K performance minimum"
    elif slot == "cpu":
        if specs.get("socket") not in r["allowed_sockets"]:
            return False, "socket not allowed"
    elif slot == "motherboard":
        if specs.get("socket") not in r["allowed_sockets"]:
            return False, "socket not allowed"
        if specs.get("ram_type") != "DDR5":
            return False, "not DDR5"
        if specs.get("form_factor") in (None, "unknown", "Mini-ITX"):
            return False, f"form factor {specs.get('form_factor')}"
        if (specs.get("dimm_slots") or 0) < r["board_min_dimm_slots"]:
            return False, f"DIMM slots {specs.get('dimm_slots')} unknown or < {r['board_min_dimm_slots']}"
        if (specs.get("m2_slots") or 0) < r["board_min_m2_slots"]:
            return False, f"M.2 slots {specs.get('m2_slots')} unknown or < {r['board_min_m2_slots']}"
    elif slot == "ram":
        if specs.get("type") != r["ram_type"]:
            return False, "wrong RAM type"
        if specs.get("total_gb", 0) < r["ram_min_gb"]:
            return False, "capacity too small"
        if specs.get("sticks") != r["ram_sticks"]:
            return False, f"{specs.get('sticks')} sticks (want {r['ram_sticks']})"
    elif slot == "ssd":
        if specs.get("capacity_tb", 0) < r["ssd_min_tb"]:
            return False, "capacity too small"
        if specs.get("pcie_gen", 0) < r["ssd_min_pcie_gen"]:
            return False, "PCIe gen too old"
        if not specs.get("known_brand"):
            return False, "unfamiliar SSD brand"
    elif slot == "psu":
        if specs.get("watts", 0) < r["psu_min_watts"]:
            return False, "wattage too low"
        rating = (specs.get("rating") or "unknown").lower()
        if rating not in RATINGS or RATINGS.index(rating) < RATINGS.index(r["psu_min_rating"].lower()):
            return False, f"80+ rating {specs.get('rating')}"
        if not specs.get("known_brand"):
            return False, "unfamiliar power supply brand"
        if specs.get("sfx"):
            return False, "small SFX size"
    elif slot == "case":
        if not specs.get("supports"):
            return False, "unknown form factor"
    return True, "ok"


def estimated_draw(cpu: dict, gpu: dict) -> int:
    return int(cpu.get("ppt_w", 150) + gpu.get("tbp_w", 350) + BASE_SYSTEM_W)


def check_build(parts: dict[str, Listing | None], cfg: dict) -> list[str]:
    """parts maps slot -> listing (cooler may be None if the CPU includes one).
    Returns a list of problems; empty means compatible."""
    p: list[str] = []
    s = {slot: (slot_specs(l, slot) if l else {}) for slot, l in parts.items()}
    need = ["gpu", "cpu", "motherboard", "ram", "ssd", "psu", "case"]
    for slot in need:
        if not parts.get(slot):
            p.append(f"missing {slot}")
    if p:
        return p
    cpu, board, ram, gpu, psu, case = (s[k] for k in ("cpu", "motherboard", "ram", "gpu", "psu", "case"))
    cooler = s.get("cooler") or {}
    if cpu.get("socket") != board.get("socket"):
        p.append(f"CPU socket {cpu.get('socket')} != board socket {board.get('socket')}")
    if ram.get("type") != board.get("ram_type"):
        p.append("RAM type does not match board")
    if board.get("dimm_slots") and ram.get("sticks", 0) > board["dimm_slots"]:
        p.append("more RAM sticks than DIMM slots")
    if board.get("form_factor") not in case.get("supports", []):
        p.append(f"{board.get('form_factor')} board does not fit {case.get('max_board')} case")
    need_w = estimated_draw(cpu, gpu) * cfg["requirements"]["psu_headroom_factor"]
    if psu.get("watts", 0) < need_w:
        p.append(f"PSU {psu.get('watts')}W < {need_w:.0f}W needed")
    if gpu.get("length_mm") and case.get("max_gpu_mm") and gpu["length_mm"] > case["max_gpu_mm"]:
        p.append(f"GPU {gpu['length_mm']}mm longer than case limit {case['max_gpu_mm']}mm")
    if cooler and cooler.get("max_w", 0) < cpu.get("ppt_w", 0):
        p.append(f"cooler handles about {cooler.get('max_w')}W but the CPU can use {cpu.get('ppt_w')}W")
    if not parts.get("cooler") and not cpu.get("includes_cooler"):
        p.append("CPU has no stock cooler and no cooler selected")
    if cooler.get("height_mm") and case.get("max_cooler_mm") and cooler["height_mm"] > case["max_cooler_mm"]:
        p.append(f"cooler {cooler['height_mm']}mm taller than case limit {case['max_cooler_mm']}mm")
    return p
