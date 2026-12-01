"""Map listing titles (and spec details, when a source provides them) to
known models + specs. Returns None when a listing can't be identified
confidently - unidentified listings are dropped, never guessed."""
from __future__ import annotations

import re
from typing import Any

# Accessory words. Ignored after with / includes / + ("includes support bracket").
_ACC = re.compile(
    r"\b("
    r"water ?blocks?|eisblock|ek-quantum|alphacool|support bracket|gpu bracket|holder for|riser|anti-sag|sag bracket|replacement fan|fan replacement|"
    r"cooling fan for|fan and heat ?sink|heat ?sink cooler|heatsink (?:only|assembly)|fan assembly|thermal pad|cable for|extension cable|sticker|decal|skin|keychain|poster|empty box|"
    r"box only|box and manual|shroud|cooler only|fans? only|pcb only|no core|no gpu core|dummy|display model|combo|bundle|lot of \d|\(\d+\) ?pack)\b", re.I)
_BACKPLATE = re.compile(r"\bbackplate\b(?!\s*(?:included|design))", re.I)
# Words that mean a whole computer; only a problem for parts that go inside one.
_SYSTEM = re.compile(r"\b(laptop|notebook|gaming desktop|desktop pc|desktop computer|gaming pc|prebuilt|pre-built|gaming computer|tower pc|"
                     r"all-in-one|mini pc|chromebook|macbook|console|ps5|xbox|workstation)\b", re.I)
_SYSTEM_OK_BEFORE = re.compile(r"\b(for|compatible with|compatible|fits|from|out of|of|pulled)\s+(?:\w+\s+){0,2}$", re.I)
_SYSTEM_OK_AFTER = re.compile(r"^\s*(?:\w+\s+){0,2}(graphics? cards?|video cards?|gpu|cpu|processor|chip|motherboard|mainboard|mobo)\b", re.I)


def _bare(title: str) -> str:
    """Drop 'with support bracket', 'includes riser'..., which describe extras rather than the item."""
    return re.sub(r"(?i)(?:\bwith\b|\bw/|\bincl\w*|\+|&)\s*(?:a\s+|an\s+|the\s+|free\s+|metal\s+|vertical\s+|gpu\s+|vga\s+)*(?:[\w\-]+\s+)?(?:support bracket|gpu bracket|anti-sag(?: bracket)?|sag bracket|"
                  r"bracket|back ?plate|riser(?: cable)?(?: support)?|fans? pack|dust filters?|extension cables?|cables?|mounting[\s\-]?(?:kit|brackets?|hardware)|brackets?)(?:\s+included)?"
                  r"|(?:support bracket|anti-sag bracket|mounting (?:kit|brackets?|hardware)|brackets?|extension cables?|riser)\s+(?:is\s+|are\s+)?(?:included|support\b)", " ", title)


def _is_system(title: str) -> bool:
    for m in _SYSTEM.finditer(title):
        if not _SYSTEM_OK_BEFORE.search(title[:m.start()]) and not _SYSTEM_OK_AFTER.search(title[m.end():]):
            return True
    return False


AM5_CHIPSETS = {"a620", "b650", "b650e", "x670", "x670e", "b840", "b850", "x870", "x870e"}
LGA1851_CHIPSETS = {"z890", "b860", "h810"}
OLD_CHIPSETS = {"b550", "x570", "b450", "a520", "x470", "b350", "z790", "b760", "h770", "h610",
                "z690", "b660", "h670"}
FEW_DIMM_CHIPSETS = {"a620", "b840", "h810"}  # often 2 DIMM slots -> require explicit spec

SSD_GEN_HINTS = {
    "990 pro": 4, "990 evo": 4, "9100 pro": 5, "980 pro": 4, "sn850x": 4, "sn850": 4, "sn7100": 4,
    "sn770": 4, "sn5000": 4, "sn8100": 5, "t500": 4, "t700": 5, "t705": 5, "t710": 5, "p3 plus": 4,
    "p310": 4, "p510": 5, "kc3000": 4, "nv3": 4, "fury renegade": 4, "mp600": 4, "mp700": 5,
    "nm790": 4, "nm710": 4, "fx900": 4, "firecuda 530": 4, "firecuda 540": 5, "990 evo plus": 4,
    "sn770m": 4, "mp44": 4, "hs-ssd-e3000": 4,
}
SUFFIX_TOKENS = {"x", "x3", "xt", "xtx", "f", "k", "kf", "g", "ti", "super", "gre", "s"}
BRAND_WORDS = {"geforce", "radeon", "nvidia", "amd", "intel"}
RATINGS = ["bronze", "silver", "gold", "platinum", "titanium"]


def norm(s: str) -> str:
    s = s.lower().replace("-", " ")
    s = re.sub(r"ti\s*super|super\s*ti", "ti super", s)
    s = re.sub(r"\b(40[678]0)s\b", r"\1 super", s)
    s = re.sub(r"[^a-z0-9.]+", " ", s)
    s = re.sub(r"(\d)([a-z])", r"\1 \2", s)
    s = re.sub(r"([a-z])(\d)", r"\1 \2", s)
    return " " + re.sub(r"\s+", " ", s).strip() + " "


def _model_pattern(name: str) -> tuple[list[str], int | None, str]:
    """('GeForce RTX 5060 Ti 16GB') -> (['5060','ti'], 16, 'rtx')"""
    toks = norm(name).split()
    vram = None
    if len(toks) >= 2 and toks[-1] == "gb" and toks[-2].isdigit():
        vram = int(toks[-2])
        toks = toks[:-2]
    toks = [t for t in toks if t not in BRAND_WORDS]
    idx = next((i for i, t in enumerate(toks) if t.isdigit() and len(t) >= 3), None)
    if idx is None:
        return toks, vram, toks[0] if toks else ""
    family = toks[0] if idx > 0 else ""
    return toks[idx:], vram, family


def match_table(title: str, table: dict[str, dict], family_words: set[str]) -> str | None:
    """Return the table key whose model number (+suffixes) appears in the title."""
    t = norm(title)
    family = any(f" {w} " in t for w in family_words)
    hits = []
    for key, spec in table.items():
        core, vram, _ = _model_pattern(spec["name"])
        # Without "RTX", "Ryzen"..., only numbers that can't mean something else count.
        if not core or not (family or len(core) > 1 or re.match(r"(40|50)[5-9]0|90[67]0", core[0])):
            continue
        for m in re.finditer(" " + " ".join(core) + " ", t):
            nxt = t[m.end():].split(" ", 1)[0]
            if nxt in SUFFIX_TOKENS:
                continue
            if vram and not re.search(rf" {vram} gb ", t):
                continue
            hits.append((len(core), key))
            break
    if not hits:
        return None
    hits.sort(reverse=True)
    best_len = hits[0][0]
    keys = {k for n, k in hits if n == best_len}
    return keys.pop() if len(keys) == 1 else None   # ambiguous -> don't guess


def _num(rx: str, s: str, cast=float):
    m = re.search(rx, s, re.I)
    return cast(m.group(1)) if m else None


def _detail(details: dict[str, str], *needles: str):
    for k, v in details.items():
        kl = k.lower()
        if all(n in kl for n in needles):
            return v
    return None


def _detail_int(details, *needles):
    v = _detail(details, *needles)
    if v is None:
        return None
    m = re.search(r"\d+", str(v))
    return int(m.group()) if m else None


def _slots(v) -> int | None:
    """'4', '4 x DIMM', 'DDR5, 2 x DIMM' -> 4, 4, 2"""
    m = re.search(r"\b([1-8])\s*(?:x|$|\s|slots?|dimm)", re.sub(r"(?i)ddr\d", " ", str(v))) if v else None
    return int(m.group(1)) if m else None


def _detail_mm(details, *needles):
    v = _detail(details, *needles)
    if v is None:
        return None
    s = str(v).lower()
    n = _num(r"(\d+(?:\.\d+)?)", s)
    if n is None:
        return None
    if "inch" in s or '"' in s or n < 40:
        return round(n * 25.4)
    return round(n)


def identify(category: str, title: str, cfg: dict, details: dict[str, str] | None = None
             ) -> tuple[str, str, dict[str, Any]] | None:
    """Return (model_key, model_name, specs) or None if not a confident match."""
    details = details or {}
    bare = _bare(title)
    if category not in ("case", "cooler") and (_ACC.search(bare) or (category == "gpu" and _BACKPLATE.search(bare))):
        return None
    if category == "gpu" and re.search(r"\b(mxm|mobile|laptop)\b", title, re.I):
        return None
    if category in ("gpu", "cpu", "motherboard") and _is_system(title):
        return None
    fn = {"gpu": _gpu, "cpu": _cpu, "motherboard": _board, "ram": _ram, "ssd": _ssd,
          "psu": _psu, "case": _case, "cooler": _cooler}.get(category)
    return fn(title, cfg, details) if fn else None


def for_gpu(t: str) -> bool:
    """An accessory made for a graphics card, however much of the card's name it repeats."""
    t = t.lower()
    return bool(re.search(r"\b(for|fits?|compatible with|suitable for|replaces?|from)\s+(?!gaming|pc|desktop|computer|4k|1440p|ai\b)(?:[\w\-/.]+\s+){0,7}?(rtx|gtx|rx|radeon|geforce)", t)
                or re.search(r"^\W*(?:\w+\s+){0,2}(water ?cool\w+|cooler|heat ?sinks?|fans?|radiator|brackets?|holder|back ?plate|cables?|adapter|connector|box|memory|thermal|block)\s+(?:for|only|set|kit|assembly)", t))


def _gpu(title, cfg, details):
    table = cfg["gpu_table"]
    key = match_table(title, table, {"rtx", "rx", "radeon", "geforce"})
    if not key:
        return None
    spec = table[key]
    t = title.lower()
    if for_gpu(t):
        return None  # "Water cooler for ASUS ... RTX 4090"
    specs = {"perf": spec["perf"], "vram_gb": spec["vram_gb"], "tbp_w": spec["tbp_w"], "older": spec.get("older", False),
             "nvidia": spec["name"].startswith("GeForce")}
    length = _detail_mm(details, "card length") or _detail_mm(details, "item length") or _num(r"\b([23]\d{2})\s*mm\b", t, int)
    if length and 150 <= length <= 400:
        specs["length_mm"] = length
    return key, spec["name"], specs


def _cpu(title, cfg, details):
    table = cfg["cpu_table"]
    key = match_table(title, table, {"ryzen", "core", "ultra"})
    if not key:
        return None
    t = title.lower()
    if re.search(r"\b(contact frame|bracket|delid\w*|engineering sample|es cpu|qualification sample|motherboard|mobo|thermal)\b", t):
        return None
    if re.search(r"\b(cooler|heatsink|fan)\s+(?:for|fits|compatible)\b", t):
        return None
    spec = table[key]
    # Many eBay CPUs are bare pulls, so a stock cooler counts only if the title says so.
    says = re.search(r"\bwraith\b|(?:\bwith|\bw/|\+|&|\bincl\w*|\band)\s*(?:amd\s*|stock\s*|box\s*|cpu\s*)*(?:cooler|heatsink|fan)\b", t)
    denies = re.search(r"\b(no|without|w/o|missing|minus|less)\s+(?:\w+\s+){0,2}(cooler|fan|wraith|heatsink)|(?:cooler|fan|wraith|heatsink)s?\s+(?:is\s+)?not\s+incl", t)
    return key, spec["name"], {"socket": spec["socket"], "ppt_w": spec["ppt_w"],
                               "includes_cooler": bool(spec.get("includes_cooler") and says and not denies),
                               "zen5": bool(re.search(r"ryzen-\d-9\d{3}", key))}


def _form_factor(t: str, largest: bool = False) -> str | None:
    t = t.lower()
    has = {"E-ATX": re.search(r"\be[\s\-]?atx\b|\bextended atx\b", t), "Mini-ITX": re.search(r"\bmini[\s\-]?itx\b|\bitx\b", t),
           "Micro-ATX": re.search(r"\bmicro[\s\-]?atx\b|\bm-?atx\b|\bµatx\b|\buatx\b", t),
           "ATX": re.search(r"(?<!micro )(?<!micro-)(?<!micro)(?<!m-)(?<!e-)(?<!extended )\batx\b(?!\s*(?:3|power|psu|12v))", t)}
    order = ["E-ATX", "ATX", "Micro-ATX", "Mini-ITX"] if largest else ["E-ATX", "Mini-ITX", "Micro-ATX", "ATX"]
    return next((f for f in order if has[f]), None)


def _board(title, cfg, details):
    t = title.lower()
    if re.search(r"\bddr4\b|antenna|\bdimm\.2\b|gen-?z\.2|i/?o shield|\bback ?plate\b|\bfor (asus|rog|msi|crosshair|maximus|gigabyte|asrock)\b|heatsink for|"
                 r"\bchipset fan\b|manual only|missing cpu|bent|bios chip", t):
        return None
    chip = None
    for c in sorted(AM5_CHIPSETS | LGA1851_CHIPSETS | OLD_CHIPSETS, key=len, reverse=True):
        if re.search(rf"\b{c}\b", t) or re.search(rf"\b{c}[a-z\-]", t):
            chip = c
            break
    if not chip or chip in OLD_CHIPSETS:
        return None
    socket = "AM5" if chip in AM5_CHIPSETS else "LGA1851"
    ff = _form_factor(_detail(details, "form factor") or "") or _form_factor(t)
    if not ff:
        # Vendor convention: B650M / B850M-... = Micro-ATX, B650I / X870I = Mini-ITX
        if re.search(rf"\b{chip}m\b|\b{chip}m[\s\-]", t) or "mortar" in t:
            ff = "Micro-ATX"
        elif re.search(rf"\b{chip}i\b|\b{chip}i[\s\-]", t):
            ff = "Mini-ITX"
    specs: dict[str, Any] = {"socket": socket, "chipset": chip.upper(), "ram_type": "DDR5",
                             "form_factor": ff or "unknown", "wifi": bool(re.search(r"wi-?fi|\bax\b|\bwifi\d", t))}
    dimm = _slots(_detail(details, "number", "memory slot") or _detail(details, "memory", "slot"))
    if dimm is None:
        m = re.search(r"\b([24])\s*-?x?\s*(?:ddr5\s*)?(?:dimms?|ram slots|memory slots)\b", t)
        dimm = int(m.group(1)) if m else None
    m2 = _detail_int(details, "m.2") or _detail_int(details, "m2")
    assumed = []
    if dimm is None:
        if ff == "Mini-ITX":
            dimm = 2
        elif chip in FEW_DIMM_CHIPSETS or ff is None:
            dimm = None
        # otherwise leave unknown: many cheap B650M boards have only 2 slots
    if m2 is None:
        if ff in ("ATX", "Micro-ATX", "E-ATX") and chip not in FEW_DIMM_CHIPSETS:
            m2 = 2
            assumed.append("2+ M.2")
    specs["dimm_slots"] = dimm
    specs["m2_slots"] = m2
    if assumed:
        specs["assumed"] = ", ".join(assumed) + " (typical for this chipset/size - verify on the listing)"
    return f"board-{chip}-{(ff or 'unknown').lower()}", f"{chip.upper()} {ff or ''} board".strip(), specs


def _ram(title, cfg, details):
    t = re.sub(r"ddr\s+5", "ddr5", title.lower())
    if "ddr5" not in t or re.search(
            r"\bc?so[\s\-]?dimms?\b|\blaptop|\bnotebook|\bddr4\b|\b262[\s\-]?pin|\bimpact\b|\br-?dimm\b|\blr-?dimm\b|\bregistered\b|\bserver\b|\bc(?:u|am)?dimm\b|\bcamm2?\b|"
            r"heat ?sink vest|heatspreader only|light enhancement|\bdummy\b|aorus 17", t):
        return None
    if re.search(r"\becc\b", t) and not re.search(r"on[\s\-]?die ecc|non[\s\-]?ecc", t):
        return None
    pins = _detail_int(details, "number of pins")
    ff = (_detail(details, "form factor") or "").lower()
    if (pins and pins != 288) or re.search(r"so-?dimm|rdimm|registered", ff + " " + (_detail(details, "ram", "type") or "").lower()):
        return None
    total = sticks = each = None
    m = re.search(r"(\d+)\s*gb\s*(?:kit\s*)?[\(\[]?\s*(\d)\s*x\s*(\d+)\s*(?:gb)?\b", t)
    if m and int(m.group(1)) == int(m.group(2)) * int(m.group(3)):
        total, sticks, each = (int(x) for x in m.groups())
    if not total:
        m = re.search(r"\b(\d{1,2})\s*gb?\s*x\s*([1248])\b(?!\s*gb)", t)
        if m:
            each, sticks = int(m.group(1)), int(m.group(2))
    if not sticks:
        m = re.search(r"\b([1248])\s*x\s*(\d{1,3})\s*gb", t) or re.search(r"\(\s*([1248])\s*x\s*(\d{1,3})\s*\)", t)
        if m:
            sticks, each = int(m.group(1)), int(m.group(2))
    if not sticks:
        return None
    total = total or sticks * each
    stated = {int(x) for x in re.findall(r"(?<![\dx])(?<!x )(\d{2,3})\s*gb(?!\s*x)", t)}
    if sticks * each != total or (stated and total not in stated and each not in stated):
        return None
    speed = _num(r"ddr5[\s\-]*(\d{4})", t, int) or _num(r"\b(\d{4})\s*(?:mt/?s|mhz)", t, int) or _num(r"\b([4-8]\d00)\b", t, int)
    cl = _num(r"\bcl\s?-?(\d{2})\b", t, int) or _num(r"(?<![a-z])c(\d{2})\b", t, int)
    flat = t.replace(".", "").replace("-", " ")
    brand = next((b for b in cfg["parts"]["used_ram_brands"] if b.lower().replace(".", "").replace("-", " ") in flat), None)
    specs = {"type": "DDR5", "total_gb": total, "sticks": sticks, "stick_gb": each,
             "speed": speed, "cl": cl, "brand": brand}
    key = f"ddr5-{total}gb-{sticks}x{each}-{speed or 'na'}-cl{cl or 'na'}"
    name = f"DDR5 {total}GB ({sticks}x{each}GB)" + (f" {speed}" if speed else "") + (f" CL{cl}" if cl else "")
    return key, name, specs


def _brand(t: str, cfg: dict, key: str) -> bool:
    flat = " " + re.sub(r"[^a-z0-9]+", " ", t) + " "
    return any(f" {re.sub(r'[^a-z0-9]+', ' ', b.lower()).strip()} " in flat for b in cfg["parts"][key])


def _ssd(title, cfg, details):
    t = title.lower()
    if re.search(r"\b(portable|external|usb|enclosure|sata|2\.5|hdd|sd card|microsd|u\.[23]|e1\.s|22110|cfexpress|heat ?sink for|adapter|ngff|caddy|dock)\b", t) \
            and not re.search(r"with heat ?sink", t):
        return None
    if "hard drive" in t and "nvme" not in t:
        return None
    ff = t + " " + (_detail(details, "form factor") or "").lower()
    if re.search(r"\b22(30|42)\b", ff) and not re.search(r"\b2280\b", ff):
        return None
    if re.search(r"\bu\.[23]\b|\b2\.5\b|\bmsata\b", (_detail(details, "form factor") or "").lower()):
        return None
    tb = _num(r"(\d+(?:\.\d+)?)\s*tb\b(?!w)", t)
    if tb is None:
        gb = _num(r"(\d{3,4})\s*gb\b(?!/s|ps)", t)
        tb = round(gb / 1000, 2) if gb else None
    if not tb or tb > 8:                 # no consumer NVMe drive is bigger than 8TB
        return None
    gen = None
    if re.search(r"gen\s?5|pcie\s?5|\b5\.0\s?x4|pcie\s?gen\s?5|pci-?e\s?5", t):
        gen = 5
    elif re.search(r"gen\s?4|pcie\s?4|\b4\.0\s?x4|pcie\s?gen\s?4|pci-?e\s?4|pci express 4", t):
        gen = 4
    elif re.search(r"gen\s?3|pcie\s?3|\b3\.0\s?x4|pci-?e\s?3|pci express 3", t):
        gen = 3
    if gen is None:
        for hint, g in sorted(SSD_GEN_HINTS.items(), key=lambda kv: -len(kv[0])):
            if hint in t:
                gen = g
                break
    nvme = "nvme" in t or any(h in t for h in SSD_GEN_HINTS)
    if not nvme or gen is None:
        return None
    tb_label = f"{tb:g}TB"
    return f"ssd-{tb_label.lower()}-gen{gen}", f"NVMe Gen{gen} {tb_label} SSD", \
        {"capacity_tb": tb, "pcie_gen": gen, "nvme": True, "known_brand": _brand(t, cfg, "ssd_brands")}


def _psu(title, cfg, details):
    t = title.lower()
    if re.search(r"\b(ups|battery|tester|server|hot[\s\-]?(?:plug|swap)|redundant|tfx|flex ?atx|1u|2u|poweredge|proliant|alienware|optiplex|inspiron|thinkstation|for (?:dell|hp|lenovo)|"
                 r"cable kit|sleeved|crypto|mining|breakout|adapter)\b", t):
        return None
    if re.search(r"\bextension\b|\bcables? (?:only|set|for)\b", t) and not re.search(r"power supply|\bpsu\b", t):
        return None
    watts = _num(r"(?<!\d)(\d{3,4})[\s\-]*w(?:atts?)?\b", t, int) or _num(r"\b(?:rm|hx|cx|ax|a|gx|rmx?)\s?(\d{3,4})[a-z]{0,3}\b", t, int)
    if not watts or not 300 <= watts <= 2500:
        return None
    m = re.search(r"80[\s\-]*(?:\+|plus)\s*-?\s*(?:certified\s*)?(bronze|silver|gold|platinum|titanium)", t)
    if m:
        rating = m.group(1)
    else:
        rating = next((x for x in ("bronze", "silver", "gold", "platinum", "titanium") if re.search(rf"\b{x}\b(?!\s*-?\s*plated)", t)), None)
    atx3 = bool(re.search(r"atx\s?(?:12v\s*)?v?3(\.\d)?\b", t))
    conn = bool(re.search(r"12v[\s\-]?2x6|12v\s?-?hpwr|pcie\s?-?(?:gen\s?)?5(?:\.[01])?\b", t))
    specs = {"watts": watts, "rating": (rating or "unknown").title(), "atx3": atx3,
             "12v_2x6": conn or atx3, "sfx": bool(re.search(r"\bsfx(?:-?l)?\b", t)), "known_brand": _brand(t, cfg, "psu_brands")}
    return f"psu-{watts}w-{rating or 'unrated'}{'-atx3' if atx3 else ''}", \
        f"{watts}W 80+ {(rating or 'unrated').title()}{' ATX 3.x' if atx3 else ''} PSU", specs


_CASE_BRANDS = re.compile(r"\b(lian li|fractal|nzxt|corsair|phanteks|montech|thermaltake|cooler master|be quiet|deepcool|antec|silverstone|hyte|jonsbo|gamemax|diypc|rosewill|"
                          r"zalman|darkflash|okinos|cougar|bitfenix|segotep|musetex|vetroo|sama|aerocool|raijintek|apevia|inwin|in win|asus|msi|gigabyte)\b", re.I)


def _case(title, cfg, details):
    t = title.lower()
    if re.search(r"\b(dell|optiplex|xps|alienware|hp|lenovo|poweredge|bezel)\b", t):
        return None
    if re.search(r"\b(open[\s\-]?(frame|air|chassis|case|studio)|diy\s+(?:open|test|frame|computer)|test bench|rack ?mount|server|mining|stand|case fans?|fans? (pack|kit)|phone|carrying|laptop|tablet|cables?|hard case|"
                 r"protective case|pelican|bag|ipad|iphone|brackets?|mainboard|riser|dust filter|hinge|feet|replacement|lego)\b", _bare(re.sub(r"(?i)vertical (?:gpu |vga )?(?:riser|mount)\w*(?: support)?", "", t))):
        return None
    if re.search(r"\b(panels?|bezel|glass|cover|door|i/?o (?:panel|board))\s*(?:only|for)\b|\bmissing\b|\bno (?:glass|side|front|panels?)\b|\bcracked\b|\bbroken\b|"
                 r"^(?:tempered glass|front|side|top) (?:side )?panel|\bpanel\b.{0,20}\bfor\b", t):
        return None
    tower = re.search(r"\b(mid|full|mini|super)?[\s\-]?tower\b", t)
    if not tower and not (_CASE_BRANDS.search(t) and re.search(r"\b(case|chassis)\b", t)):
        return None                      # brackets and benches also call themselves a "case"
    if not re.search(r"\b(case|chassis|tower)\b", t) or (_SYSTEM.search(t) and re.search(r"\b(ryzen|rtx|rx \d|i[3579]-|\d+gb)\b", t)):
        return None
    ff = _form_factor(t, largest=True)
    if not ff:
        ff = _form_factor(str(_detail(details, "motherboard") or _detail(details, "form factor") or ""), largest=True)
    if not ff:
        return None
    supports = {"E-ATX": ["E-ATX", "ATX", "Micro-ATX", "Mini-ITX"],
                "ATX": ["ATX", "Micro-ATX", "Mini-ITX"],
                "Micro-ATX": ["Micro-ATX", "Mini-ITX"],
                "Mini-ITX": ["Mini-ITX"]}[ff]
    specs: dict[str, Any] = {"max_board": ff, "supports": supports}
    gl = _detail_mm(details, "graphics", "length") or _detail_mm(details, "gpu", "length") or _detail_mm(details, "video card", "length")
    ch = _detail_mm(details, "cooler", "height")
    if gl and 150 <= gl <= 600:
        specs["max_gpu_mm"] = gl
    if ch and 60 <= ch <= 250:
        specs["max_cooler_mm"] = ch
    return f"case-{ff.lower()}", f"{ff} case", specs


_TOWER = re.compile(r"\b(tower|dual[\s\-]?tower|twin[\s\-]?tower|heat ?pipes?|[4-8]\s?hp|peerless|phantom spirit|hyper\s?2\d\d|nh-?[udp]\d+\w*|ak[46][02]0|assassin|se-2\d\d\w*|freezer|pure rock|"
                    r"dark rock|gammaxx|vetroo|fuma|mugen|macho|silver soul|royal\w*|ag[46][02]0|ak500|burst|120mm|140mm)\b", re.I)
_BASIC = re.compile(r"\b(wraith|stealth|prism|spire|low[\s\-]?profile|slim|top[\s\-]?flow|down[\s\-]?draft|(?:80|90|92)\s?mm|stock|oem|height\s*\d\dmm)\b", re.I)


def _cooler(title, cfg, details):
    t = title.lower()
    t2 = _bare(t)
    if re.search(r"\b(thermal paste|thermal compound|case fan|fan only|replacement|laptop|gpu|graphics|m\.2|ssd|ram cooler|mounting[\s\-]?(?:kit|bracket|hardware)|brackets?|holder|contact frame|"
                 r"fixing|anti[\s\-]?bend\w*|backplane|screws?|adapter|pad|radiator only|incomplete|water ?block|pump only|threadripper|epyc|xeon|str5|strx4|tr4|sp[356]|3647|2011|4677|[12]u|pc fan|\d\s*-?pack)\b", t2):
        return None
    amd = re.search(r"\bam5\b", t) or re.search(r"am5", (_detail(details, "socket") or "").lower())
    if not amd:
        if re.search(r"\bam4\b", t) and not re.search(r"am4\s*/\s*(?:am)?5|am4\s*&\s*5", t):
            return None
        if re.search(r"\blga\s?\d{3,4}\b|\bintel\b", t) and not re.search(r"\bamd\b", t):
            return None
    sock = (_detail(details, "socket") or "").lower()
    if sock and re.search(r"lga|am4|am3", sock) and not re.search(r"am5", sock) and not amd:
        return None
    specs: dict[str, Any] = {"am5": bool(amd)}
    if re.search(r"\b(aio|liquid|water|all[\s\-]in[\s\-]one)\b", t):
        rad = _num(r"\b(120|140|240|280|360|420)\s*mm\b", t, int) or _num(r"\b(120|140|240|280|360|420)\b", t, int)
        if not rad:
            return None
        specs.update(type="AIO", radiator_mm=rad, max_w=140 if rad < 240 else 250)
        return f"cooler-aio-{rad}", f"{rad}mm AIO liquid cooler", specs
    words = t.replace("cooler master", " ").replace("coolermaster", " ")
    if not re.search(r"\b(cpu cooler|air cooler|heat ?sink|tower cooler|cpu (?:cooling )?fan|cooler|wraith|hyper\s?2\d\d|nh-?[udpl]\d+\w*|peerless|phantom spirit|ak[46][02]0|dark rock|pure rock|fuma|mugen)\b", words):
        return None
    basic = bool(_BASIC.search(t)) and not re.search(r"dual[\s\-]?tower|tower", t)
    specs.update(type="Air", max_w=95 if basic or not _TOWER.search(t) else 180)
    h = _detail_mm(details, "height") or _num(r"\b(1[4-7]\d)\s*mm\b(?!\s*(?:fan|pwm))", t, int)
    if h == 140:
        h = None                         # a 140mm fan, not a height
    if h and 25 <= h <= 190:
        specs["height_mm"] = h
    return ("cooler-basic", "Basic CPU cooler", specs) if specs["max_w"] < 100 else ("cooler-tower", "Tower CPU cooler", specs)


_STOP = {"gpu", "graphics", "card", "video", "cpu", "processor", "desktop", "motherboard", "mobo", "mainboard", "power", "supply", "psu", "case", "tower", "chassis", "cooler", "ram",
         "memory", "kit", "new", "used", "pc", "computer", "nvidia", "amd", "intel", "geforce", "radeon", "ssd", "drive", "solid", "state", "for", "gaming", "a", "the", "gold", "rated", "core"}


def _units(s: str) -> list[str]:
    s = norm_light(s)
    return s.split()


def norm_light(s: str) -> str:
    s = s.lower().replace("-", " ")
    s = re.sub(r"pci(?:e| express)?\s*(?:gen\s*)?([345])(?:\.0)?(?:\s*x4)?|gen\s*([345])(?:\s*x\s*4)?", lambda m: f" gen{m.group(1) or m.group(2)} ", s)
    s = re.sub(r"ddr\s+(\d)", r"ddr\1", s)
    s = re.sub(r"(\d+(?:\.\d+)?)\s*(tb|gb|mm)\b", r" \1\2 ", s)
    s = re.sub(r"\b(\d{3,4})\s*w(?:atts?)?\b", r" \1w ", s)
    s = re.sub(r"ti\s*super", "ti super", s)
    s = re.sub(r"\b([a-z]{2,3})(\d{4})", r"\1 \2", s)           # rtx4070 -> rtx 4070
    s = re.sub(r"\b(\d{4})(ti|xt|xtx|super)\b", r"\1 \2", s)    # 4070ti -> 4070 ti
    s = re.sub(r"\b(i[3579])\s+(\d{4,5})", r"\1\2", s)
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9.]+", " ", s)).strip()


def keyword_match(keyword: str, title: str) -> bool:
    """Every meaningful word of the search is in the title, and a model number isn't a different model
    ("RTX 4060" does not match "RTX 4060 Ti")."""
    k, t = _units(keyword), _units(title)
    tset = set(t)
    for i, w in enumerate(k):
        if w in _STOP:
            continue
        if w not in tset:
            return False
        if re.fullmatch(r"\d{4}", w):
            follows = k[i + 1] if i + 1 < len(k) else ""
            ok = False
            for j, x in enumerate(t):
                if x == w:
                    nxt = t[j + 1] if j + 1 < len(t) else ""
                    if nxt not in ("ti", "super", "xt", "xtx", "gre") or nxt == follows:
                        ok = True
            if not ok:
                return False
    return True


def accessory(category: str, title: str) -> bool:
    """Obvious non-parts, for searches outside the known models."""
    if _ACC.search(title):
        return True
    if category in ("gpu", "cpu", "motherboard") and _is_system(title):
        return True
    if category == "gpu" and for_gpu(title):
        return True
    return category in ("case", "cooler", "psu") and bool(re.search(r"\b(panel|glass|bracket|mounting|cable|screws?|only)\b", title, re.I))
