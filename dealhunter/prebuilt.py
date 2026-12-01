"""Read specs from a prebuilt's title, options, item specifics and description, and judge it against the target."""
from __future__ import annotations

import re

from . import plan
from .filters import clean_text
from .models import Listing

GPU_RX = re.compile(
    r"(?<![a-z0-9.])(?:(rtx|gtx|rx|arc)\s*-?\s*)?(a\d{3}|b\d{3}|\d{4})\s*-?\s*"
    r"(ti\s*-?\s*super|super\s*-?\s*ti|ti|super|xtx|xt|gre|s(?=[^a-z0-9]|$))?(?![a-z0-9])")
CPU_RX = re.compile(
    r"(\b(?:ryzen\s*|r)[3579](?:\s*pro)?[\s\-]*\d{4}(?:x3d|xt|x|gt|ge|g|f)?\b|\bryzen[\s\-]*\d{4}(?:x3d|xt|x|gt|ge|g|f)?\b"
    r"|\b(?:core\s*)?ultra\s*[579][\s\-]*\d{3}[a-z]{0,2}\b"
    r"|\bi[3579][\s\-]*\d{4,5}(?:kf|ks|k|f|t|hx|hk|hs|h|u)?\b|\bi[3579]-\d{3}\b|(?<![a-z0-9])\d{4}x3d\b"
    r"|\bthreadripper\s*(?:pro\s*)?\d{4}\w*|\be[357]-\d{4}\w?(?:\s*v\d)?|\bfx[\s\-]*\d{4}\b|\bxeon\s*[a-z]?\d?[\s\-]*\d{4}\w*(?:\s*v\d)?|\bxeon\b|\bpentium\b|\bceleron\b|\bathlon\b|\ba(?:6|8|10|12)-\d{4}\w?|\bcore 2 \w+)", re.I)
FAMILY_RX = re.compile(r"\b(ryzen\s*[3579]|r[3579](?=\s)|(?:intel\s*)?core\s*i[3579]|i[3579](?![\w])|core\s*ultra\s*[579])\b", re.I)
GEN_RX = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)[\s\-]*gen", re.I)
LAPTOP_RX = re.compile(r"\bmini\s?pc\b|\bminisforum\b|\bnuc\b|\bblade\b|\bmax-?q\b|\bzephyrus\b|\bstrix g\d\d\b|\blaptop\b|\bnotebook\b|"
                       r"\bmobile gpu\b|\bi[3579][\s\-]*\d{4,5}\s?h[xks]?\b|\b\d{3}hx?\b|\b\d{4,5}hx\b|\ball[\s\-]in[\s\-]one\b(?!\s*(?:liquid|water|cool|cpu|aio))", re.I)
GPU_FIELD = re.compile(r"gpu|graphic|video card|\bcard\b", re.I)


def gpus_in(text: str, table: dict) -> list[str]:
    """Normalized GPU names such as 'RTX 4070 Ti Super', in order, without repeats."""
    t = CPU_RX.sub(" | ", text.lower())                          # "Ryzen 7 7700" is not an RX 7700
    t = re.sub(r"ddr[45][\s\-]*\d{4}|\d{4}\s*(?:mhz|mt/?s|rpm|w\b)", " | ", t)     # nor is DDR5-6800
    nums = {re.search(r"\d{4}", s["name"]).group() for s in table.values()}
    out = []
    for m in GPU_RX.finditer(t):
        fam, num, suf = m.groups()
        suf = re.sub(r"[\s\-]+", "", suf or "")
        if not fam:
            # A bare number is a GPU only with a suffix, or if it can't be a CPU / RAM speed.
            if num not in nums or not (suf or re.match(r"(40|50)\d0|90[67]0", num)):
                continue
        if fam in ("rtx", "gtx", "rx") and not num.isdigit():
            continue
        fam = fam or ("rx" if suf in ("xt", "xtx", "gre") or num.startswith(("6", "7", "90")) else "rtx")
        if suf == "s" and not re.match(r"40[678]0", num):
            suf = ""
        name = {"tisuper": "Ti Super", "superti": "Ti Super", "super": "Super", "s": "Super", "ti": "Ti",
                "xt": "XT", "xtx": "XTX", "gre": "GRE"}.get(suf, "")
        full = " ".join(x for x in (fam.upper(), num, name) if x)
        if full not in out:
            out.append(full)
    return out


def gpu_entry(name: str | None, table: dict) -> dict | None:
    for s in table.values():
        short = re.sub(r"^(GeForce|Radeon)\s+|\s+\d+GB$", "", s["name"])
        if name and short.lower() == name.lower():
            return s
    return None


def _ram(text: str, table: dict, gpu: str | None) -> int | None:
    text = re.sub(r"(?i)\b(\d{1,3})\s*g\s+(ram|ddr)", r"\1gb \2", text)
    t = re.sub(r"(?:supports?(?:\s+up to)?|up to|upgrad\w+\s+to|max(?:imum)?(?:\s+of)?|expandable to)\s*:?\s*\d{1,3}\s*gb(?:\s*(?:of\s*)?(?:ram|memory|ddr\d))?", " ", text.lower())
    kit = (re.search(r"\b([24])\s*x\s*(\d{1,2})\s*gb", t) or re.search(r"\(\s*([24])\s*x\s*(\d{1,2})\s*\)", t))
    if kit:
        return int(kit.group(1)) * int(kit.group(2))
    kit = re.search(r"\b(\d{1,2})\s*gb\s*x\s*([24])\b", t)
    if kit:
        return int(kit.group(1)) * int(kit.group(2))
    m = (re.search(r"(?<!\d)(\d{1,3})\s*gb\s*(?:of\s*)?(?:[a-z\-]+\s+)?ddr[345]", t)
         or re.search(r"\bddr[345][\s\-]*(?:\d{4}\s*(?:mhz|mt/?s)?\s*)?(\d{1,3})\s*gb", t)
         or re.search(r"(?<!\d)(\d{1,3})\s*gb\s*(?:of\s*)?(?:[a-z\-]+\s+)?ram\b", t)
         or re.search(r"(?<!\d)(\d{1,3})\s*gb\s*installed", t)
         or re.search(r"\bram\s*:?\s*(\d{1,3})\s*gb", t))
    if m:
        return int(m.group(1))
    e = gpu_entry(gpu, table)
    if not (e and gpu and re.search(rf"{gpu.split()[1]}[^|,]{{0,14}}\d+\s*gb\s*memory", t)):
        m = re.search(r"(?<!\d)(\d{1,3})\s*gb\s*(?:system\s*)?memory\b", t) or re.search(r"(?<!video )memory\s*:?\s*(\d{1,3})\s*gb", t)
        if m:
            return int(m.group(1))
    cands = {int(m.group(1)) for m in re.finditer(
        r"(?<!\d)(8|16|24|32|48|64|96|128)\s*gb(?!\s*(?:gddr|vram|video|ssd|nvme|m\.2|hdd|graphics|gpu|rtx|rx|radeon|geforce))", t)}
    cands -= {e["vram_gb"]} if e else set()
    if len(cands) > 1:
        cands -= {_gpu_vram(text, gpu, table)}
    return cands.pop() if len(cands) == 1 else None


def _size_tb(num: str, unit: str) -> float:
    return float(num) * (1 if unit == "tb" else 0.001)


def _storage(text: str) -> tuple[float | None, float | None]:
    """(SSD TB, hard-drive TB) stated in the text."""
    text = re.sub(r"(?i)\b(\d{1,2})\s*t\s+(ssd|nvme|hdd|m\.2)", r"\1tb \2", text)
    t = re.sub(r"(?:up to|supports?|upgrad\w+ to)\s*\d+(?:\.\d+)?\s*(?:tb|gb)\s*\w*", " ", text.lower())
    ssd = hdd = None
    used = []
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(tb|gb)\s*((?:(?:gen\s?\d\w*|pcie|m\.2|m2|nvme|sata|solid state|wd|samsung|crucial|drive|[34]\.0|x4|\d\s?x\s?\d)\s*)*)"
                         r"(ssd|nvme|m\.2|hdd|hard drive|hard disk|storage|solid state)?", t):
        kind = (m.group(3) + " " + (m.group(4) or "")).strip()
        if not kind:
            continue
        used.append(m.span())
        tb = _size_tb(m.group(1), m.group(2))
        if re.search(r"hdd|hard d", kind):
            hdd = round((hdd or 0) + tb, 3)
        else:
            ssd = round((ssd or 0) + tb, 3)
    if ssd is None and hdd is None:
        tbs = re.findall(r"(\d+(?:\.\d+)?)\s*(tb)\b", t)
        if tbs:
            ssd = round(sum(_size_tb(*d) for d in tbs), 3)
    return ssd, hdd


def _aspect(aspects: dict, *names: str) -> str | None:
    for n in names:
        v = aspects.get(n.lower())
        if v and not re.search(r"up to|configur|choose|select|drop.?down|upgrade|see |custom|not include|does not apply|^n/?a$|\bnone\b|unbranded", v, re.I):
            return v
    return None


def _one_size(v: str | None) -> float | None:
    found = re.findall(r"(\d+(?:\.\d+)?)\s*(tb|gb)", (v or "").lower())
    return _size_tb(*found[0]) if len(found) == 1 else None


def _model_no(cpu: str | None) -> str | None:
    m = re.search(r"\d{3,5}", re.sub(r"\b(?:ryzen|r|i|ultra)\s*[3579]\b", " ", (cpu or "").lower()))
    return m.group() if m else None


def _tidy(cpu: str) -> str:
    c = re.sub(r"\s+", " ", cpu).strip(" ,-")
    c = re.sub(r"(?i)\bryzen\s*([3579])[\s\-]*", r"Ryzen \1 ", c)
    c = re.sub(r"(?i)\br([3579])[\s\-]+(?=\d{4})", r"Ryzen \1 ", c)
    c = re.sub(r"(?i)\bi([3579])[\s\-]*(?=\d)", r"i\1-", c)
    c = re.sub(r"(?i)\b(\d{4})(x3d|xt|x|g|f)\b", lambda m: m.group(1) + m.group(2).upper(), c)
    return re.sub(r"(?i)\b(i[3579]-\d{4,5})([a-z]+)\b", lambda m: m.group(1) + m.group(2).upper(), c).strip()


def find_cpu(title: str, asp: dict, desc: str, notes: list[str], option: str = "") -> tuple[str | None, bool, bool]:
    """(text to show, model known, sources conflict)"""
    spec = " ".join(v for v in (_aspect(asp, n) for n in ("Processor Model", "Processor", "Processor Type", "CPU")) if v)
    o, t = CPU_RX.search(option), CPU_RX.search(title)
    cands = [m.group(0) for m in (o,) if m] or [m.group(0) for m in (t,) if m]
    smodels = [m.group(0) for m in CPU_RX.finditer(spec)]
    ofam = FAMILY_RX.search(option)
    if ofam and not o and cands and ofam.group(0).lower().replace(" ", "")[:5] not in cands[0].lower().replace(" ", ""):
        return f"{_tidy(ofam.group(0))} (model not stated)", False, False   # the option swaps the CPU
    dm = None
    m = re.search(r"\b(?:cpu|processor)\b\s*(?:model|name)?\s*[:\-]?\s*([^\n]{0,70})", desc, re.I)
    if m and CPU_RX.search(m.group(1)):
        dm = CPU_RX.search(m.group(1)).group(0)
    if not dm:
        uniq = {_model_no(x.group(0)): x.group(0) for x in CPU_RX.finditer(desc)}
        if len(uniq) == 1:
            dm = next(iter(uniq.values()))
    known = cands + smodels[:1] + ([dm] if dm else [])
    known = [k for k in known if _model_no(k) or old_cpu(k)]
    if known:
        nums = {_model_no(k) for k in known if _model_no(k)}
        if len(nums) > 1 and not o:
            old = next((k for k in known if old_cpu(k)), None)
            notes.append("listing names different processors: " + ", ".join(dict.fromkeys(_tidy(k) for k in known)))
            return _tidy(old or known[0]), bool(old), True
        return _tidy(known[0]), True, False
    g = GEN_RX.search(f"{title} {spec}")
    fam = FAMILY_RX.search(option) or FAMILY_RX.search(title) or FAMILY_RX.search(spec)
    if g and not re.search(r"ryzen", f"{title} {spec}", re.I):
        return _tidy(f"{fam.group(0) if fam else 'Intel'} {g.group(1)}th Gen"), True, False
    if fam:
        return _tidy(fam.group(0)) + ("" if "ultra" in fam.group(0).lower() else " (model not stated)"), "ultra" in fam.group(0).lower(), False
    return None, False, False


def old_cpu(cpu: str | None) -> bool:
    """Intel before 12th gen or Ryzen before 5000: would hold back a fast GPU."""
    c = (cpu or "").lower()
    if re.search(r"xeon|pentium|celeron|athlon|\bfx\b|\bfx-|core 2|\ba(6|8|10|12)-", c):
        return True
    if re.search(r"\be[357]-\d{4}", c):
        return True
    m = re.search(r"threadripper\s*(?:pro\s*)?(\d)\d{3}", c)
    if m:
        return int(m.group(1)) < 5
    m = re.search(r"\bi[3579]\s*-?\s*(\d{3,5})", c)
    if m:
        return len(m.group(1)) <= 4 or int(m.group(1)[:2]) < 12
    m = re.search(r"(?:ryzen|\br)\s*(?:[3579]\s*)?(?:pro\s*)?-?\s*(\d)\d{3}", c)
    if m:
        return int(m.group(1)) < 5
    m = GEN_RX.search(c)
    return bool(m and int(m.group(1)) < 12 and "ryzen" not in c)


def _gpu_vram(text: str, gpu: str | None, table: dict) -> int | None:
    """Memory actually stated for cards sold in two sizes (5060 Ti, 9060 XT, 4060 Ti)."""
    if not gpu or gpu.lower() not in ("rtx 5060 ti", "rtx 4060 ti", "rx 9060 xt"):
        return None
    num = gpu.split()[1]
    m = re.search(rf"{num}\s*(?:ti|xt)?\W{{0,3}}(?:oc\s*)?(8|16)\s*gb?\b", text.lower()) or re.search(rf"\b(8|16)\s*gb\s*(?:gddr\w*\s*)?(?:rtx|rx)?\s*{num}", text.lower())
    return int(m.group(1)) if m else 8


def parse_specs(title: str, table: dict, detail: dict | None = None, options: dict[str, str] | None = None) -> tuple[dict, list[str]]:
    """Option beats title, title beats item specifics, specifics beat the description; conflicts are noted."""
    notes: list[str] = []
    options = options or {}
    opt = " | ".join(options.values())
    asp = {a.get("name", "").lower(): str(a.get("value", "")) for a in (detail or {}).get("localizedAspects") or []}
    desc = clean_text((detail or {}).get("description"))
    og, tg = gpus_in(opt, table), gpus_in(title, table)
    fields = [v for k, v in asp.items() if GPU_FIELD.search(k) and k not in {x.lower() for x in options}]
    ag = list(dict.fromkeys(g for v in fields for g in gpus_in(v, table)))
    gpu_option = any(GPU_FIELD.search(k) for k in options)
    if og:
        gpu = og[0] if len(og) == 1 else None
    elif gpu_option:
        gpu = None                       # "Use your own", "Integrated graphics"...
    elif len(tg) > 1:
        notes.append("title names several GPUs: " + ", ".join(tg))
        gpu = None
    else:
        gpu = tg[0] if tg else (ag[0] if len(ag) == 1 else None)
        if tg and ag and tg[0] not in ag:
            notes.append(f"title says {tg[0]} but item specifics say {', '.join(ag)}")
            gpu = None                   # conflicting -> unverified, never assume the better one
        if not gpu and not tg and not ag and desc and not options:
            dg = gpus_in(desc, table)
            gpu = dg[0] if len(dg) == 1 else None
    cpu, cpu_known, cpu_conflict = find_cpu(title, asp, desc, notes, opt)

    def pick(label, a, b, unit):
        if a and b and abs(a - b) > 0.1 * a:
            notes.append(f"{label}: title says {a:g}{unit}, item specifics say {b:g}{unit}; using the lower")
            return min(a, b)
        return a or b
    # An option like "RTX 4070 Ti Super 16GB" states the card's memory, not the PC's.
    opt_ram_text = " | ".join(v for v in options.values() if not gpus_in(v, table) or re.search(r"\bram\b|ddr", v, re.I))
    oram = _ram(opt_ram_text, table, gpu)
    base_title = title
    if og:                                # sizes in the title may belong to the other GPUs it lists
        base_title = GPU_RX.sub(" | ", CPU_RX.sub(" | ", title.lower()))
    ar = _one_size(_aspect(asp, "RAM Size", "Memory", "RAM", "System Memory"))
    aram = round(ar * 1000) if ar and ar < 1 else None
    ram = oram or pick("RAM", _ram(base_title, table, gpu), aram, "GB")
    if not ram and desc and not options:
        ram = _ram(desc, table, gpu)
    # storage
    ossd, ohdd = _storage(opt)
    tssd, thdd = _storage(title)
    assd, hd_text = _one_size(_aspect(asp, "SSD Capacity")), _aspect(asp, "Hard Drive Capacity") or ""
    ahdd = _one_size(hd_text)
    if ahdd and re.search(r"ssd|nvme", hd_text, re.I):
        assd, ahdd = assd or ahdd, None
    mentions_hdd = re.search(r"\bhdd\b|hard (?:disk|drive)", f"{title} {desc} {asp.get('storage type', '')}", re.I)
    if ahdd and (ahdd == assd or not mentions_hdd):
        assd, ahdd = assd or ahdd, None   # sellers often repeat one drive in both fields
    assd = assd or (None if ahdd else _one_size(_aspect(asp, "Storage Capacity", "Storage")))
    if ossd or ohdd:
        ssd, hdd = ossd, ohdd
    else:
        ssd, hdd = pick("Storage", tssd, assd if not thdd else None, "TB"), thdd if (tssd or thdd) else ahdd
        if not ssd and not hdd and desc and not options:
            dssd, dhdd = _storage(" ".join(re.findall(r"[^\n]*(?:storage|ssd|nvme|hdd|hard drive)[^\n]*", desc, re.I)[:3]))
            ssd, hdd = dssd, dhdd
    storage = round((ssd or 0) + (hdd or 0), 3) or None
    if hdd and ssd:
        notes.append(f"{ssd:g}TB SSD + {hdd:g}TB hard drive")
    text = f"{title} {opt} {cpu or ''} {' '.join(fields)}"
    if LAPTOP_RX.search(re.sub(r"(?i)no laptop|not a laptop", "", text)):
        notes.append("looks like a mini PC or laptop chip, so the GPU may be the slower laptop version")
        gpu = None
    body = f"{title}\n{desc}"
    if re.search(r"\bddr4\b", body, re.I) and not re.search(r"\bddr5\b", title, re.I):
        notes.append("uses DDR4 (older platform, fewer CPU upgrades)")
    m = re.search(r"(?:psu|power supply)[^\n]{0,60}?\b(\d{3,4})\s*w(?:atts?)?\b|\b(\d{3,4})\s*w(?:atts?)?\b[^\n]{0,30}(?:psu|power supply)", body, re.I)
    watts = int(m.group(1) or m.group(2)) if m else None
    if watts and watts < 850:
        notes.append(f"{watts}W power supply (your parts standard is 850W)")
    if re.search(r"(?:gen\s?3|pcie\s?3(?:\.0)?)[^\n]{0,25}(?:ssd|nvme)|(?:ssd|nvme)[^\n]{0,25}(?:gen\s?3|pcie\s?3)", body, re.I):
        notes.append("older Gen3 SSD")
    return {"gpu": gpu, "cpu": cpu, "cpu_known": cpu_known, "cpu_conflict": cpu_conflict, "ram_gb": ram, "storage_tb": storage, "ssd_tb": ssd, "hdd_tb": hdd,
            "vram_gb": _gpu_vram(f"{opt or title} {' '.join(fields)}", gpu, table), "windows": bool(re.search(r"windows\s*1[01]|\bwin\s?1[01]", body, re.I)),
            "wifi": bool(re.search(r"wi-?fi", body, re.I)), "psu_w": watts}, notes


def complete(specs: dict) -> bool:
    return all(specs.get(k) for k in ("gpu", "cpu_known", "ram_gb", "storage_tb"))


def judge(l: Listing, cfg: dict) -> None:
    """Set verdict: meets / near / unverified / below / auction."""
    t, s = cfg["target"], l.specs
    miss, unknown, hard = [], [], False
    if not s.get("gpu"):
        unknown.append("GPU not confirmed")
    else:
        e = gpu_entry(s["gpu"], cfg["gpu_table"])
        if not e:
            miss.append(f"{s['gpu']} is below the 4K target or not in the GPU table")
            hard = True
        else:
            l.perf = e["perf"]
            if not plan.brand_ok(e["name"], cfg):
                brand = plan.BRAND_NAMES.get(plan.gpu_brand(e["name"]), "another brand")
                miss.append(f"{s['gpu']} is {brand}, and you picked {' or '.join(plan.BRAND_NAMES[b] for b in plan.gpu_brands(cfg))} only")
                hard = True
            elif e["perf"] < t["min_gpu_perf"]:
                miss.append(f"{s['gpu']} is slower than RTX 4070 / RX 7800 XT class")
                hard = e["perf"] < t["near_gpu_perf"]
            elif e.get("older"):
                miss.append(f"{s['gpu']} is fast enough but older than RTX 40 / RX 7000")
            vram = s.get("vram_gb") or e["vram_gb"]
            if vram < t["min_gpu_vram_gb"]:
                miss.append(f"{s['gpu']} has {vram}GB of memory (you want {t['min_gpu_vram_gb']}GB)")
    if old_cpu(s.get("cpu")):
        miss.append(f"old processor ({s['cpu']}) would hold the GPU back")
    elif s.get("cpu_conflict"):
        unknown.append("processor not confirmed")
    elif not s.get("cpu_known"):
        unknown.append("processor model not stated")
    if not s.get("ram_gb"):
        unknown.append("RAM not stated")
    elif s["ram_gb"] < t["ram_gb"]:
        miss.append(f"{s['ram_gb']:g}GB RAM (upgrade to {t['ram_gb']:g}GB)")
        hard |= s["ram_gb"] < min(t["near_ram_gb"], t["ram_gb"])
    if not s.get("storage_tb"):
        unknown.append("storage not stated")
    elif s["storage_tb"] < t["storage_tb"] * 0.93:          # 960GB counts as 1TB
        miss.append(f"{s['storage_tb'] * 1000:.0f}GB storage (add a drive)")
    elif s.get("hdd_tb") and not s.get("ssd_tb"):
        miss.append("storage is a hard drive, not an SSD")
    over = plan.counted(l.total, cfg) - t["budget_usd"]
    if over >= 0:
        miss.append(f"${over:,.2f} over budget" if over >= 0.01 else "exactly at your budget, not under it")
        hard |= plan.counted(l.total, cfg) > t["budget_usd"] * (1 + t["near_over_budget_pct"] / 100)
    elif l.total * plan.tax_mult(cfg) >= t["budget_usd"]:
        l.notes.append("over budget once estimated sales tax is added")
    l.reasons = miss + unknown
    if hard or len(miss) > t["near_max_misses"]:
        l.verdict = "below"
    elif l.auction:
        l.verdict = "auction"
    elif unknown:
        l.verdict = "unverified"
    else:
        l.verdict = "near" if miss else "meets"
