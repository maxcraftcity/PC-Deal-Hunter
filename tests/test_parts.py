import itertools
import random

from .conftest import ident, mk
from dealhunter import plan
from dealhunter.catalog import identify, keyword_match
from dealhunter.compat import check_build, meets_requirements
from dealhunter.optimizer import SLOTS, fastest_under, ladder
from dealhunter.search import choose, flag_prices


def pick(parts, s):
    return next(l for l in parts if s in l.title)


def test_ladder_and_fastest(parts, cfg):
    b, c = ladder(parts, cfg)
    assert [x.gpu.model_key for x in b] == ["rx-7800-xt", "rx-9070-xt"]           # no 12GB, no older card
    assert b[0].total == 1110 and b[0].parts["cooler"] is None and "B650" in b[0].parts["motherboard"].title
    f = fastest_under(b, c, cfg, 1800)
    assert f.gpu.model_key == "rx-9070-xt" and f.parts["ssd"].specs["capacity_tb"] == 2 and f.total <= 1800


def test_cooler_must_handle_cpu(parts, cfg):
    only = [l for l in parts if l.category != "cpu"] + [pick(parts, "7700X")]
    b, _ = ladder(only, cfg)
    assert "Peerless" in b[0].parts["cooler"].title                               # the $18 cooler is too small
    bad = dict(b[0].parts, cooler=pick(parts, "Wraith Stealth AM5"))
    assert any("cooler" in p for p in check_build(bad, cfg))


def test_compat_problems(parts, cfg):
    p = dict(ladder(parts, cfg)[0][0].parts)
    assert check_build(p, cfg) == []
    assert any("fit" in x for x in check_build(dict(p, case=pick(parts, "NR200P")), cfg))
    p["gpu"].specs["tbp_w"] = 575
    assert any("PSU" in x for x in check_build(p, cfg))


def test_no_build_when_part_missing(parts, cfg):
    for c in ("psu", "ram", "cpu", "ssd", "case", "motherboard"):
        assert ladder([l for l in parts if l.category != c], cfg)[0] == []


def test_cheapest_matches_brute_force(cfg):
    """The picker must find the true minimum, not just a good one."""
    rng = random.Random(7)
    pool = {"gpu": ["XFX Radeon RX 7800 XT 16GB", "Gigabyte GeForce RTX 5080 16GB"],
            "cpu": ["AMD Ryzen 5 7600", "AMD Ryzen 5 7600 with Wraith Stealth", "AMD Ryzen 7 7700X", "AMD Ryzen 7 9800X3D", "AMD Ryzen 7 9700X"],
            "motherboard": ["MSI B650 GAMING PLUS WIFI AM5 ATX", "ASUS B650M-A AM5 Micro ATX"],
            "ram": ["CORSAIR 32GB (2x16GB) DDR5 6000MHz CL30", "Kingston 32GB (2x16GB) DDR5 5200MHz"],
            "ssd": ["WD_BLACK SN7100 1TB NVMe Gen4"],
            "psu": ["CORSAIR 850W 80 Plus Gold ATX 3.1", "MSI 1000W 80 Plus Gold", "Seasonic 1200W 80 Plus Platinum ATX 3.1"],
            "case": ["Montech ATX Mid Tower Case", "Cooler Master Mini-ITX Mini Tower Case", "Corsair Micro ATX Mini Tower Case"],
            "cooler": ["Thermalright Peerless Assassin CPU Air Cooler AM5", "Wraith Stealth AM5 CPU Cooler", "MSI 240mm AIO liquid cooler AM5"]}
    for _ in range(60):
        ls = [ident(cfg, c, t, rng.randint(40, 400), f"{c}{i}{n}") for c, ts in pool.items() for i, t in enumerate(ts) for n in range(rng.randint(1, 2))]
        got = {b.gpu.model_key: b.total for b in ladder(ls, cfg)[0]}
        by = {c: [l for l in ls if l.category == c and meets_requirements(c, l.specs, cfg)[0]] for c in SLOTS}
        true = {}
        cheap = {c: {} for c in SLOTS}
        for c in SLOTS:                           # cheapest of each distinct title is enough for an exact answer
            for l in by[c]:
                if l.title not in cheap[c] or l.total < cheap[c][l.title].total:
                    cheap[c][l.title] = l
        for combo in itertools.product(*[list(cheap[c].values()) + ([None] if c == "cooler" else []) for c in SLOTS]):
            p = dict(zip(SLOTS, combo))
            if check_build(p, cfg):
                continue
            t, k = round(sum(l.total for l in combo if l), 2), p["gpu"].model_key
            true[k] = min(true.get(k, 1e9), t)
        assert got == true


def test_price_sanity(cfg):
    ls = [ident(cfg, "gpu", f"XFX Radeon RX 7800 XT 16GB #{i}", 650 + i, i) for i in range(6)] + [ident(cfg, "gpu", "PNY RTX 4090 24GB", 312, "odd")]
    flag_prices(ls, cfg)
    assert [l.item_id for l in ls if l.flag == "scam"] == ["odd"]


def test_choose_best_value_across_kinds(parts, cfg):
    b, c = ladder(parts, cfg)
    pre = mk("prebuilt", "PC", 1111, perf=48)
    pre.specs, pre.verdict = {"gpu": "RX 9070"}, "meets"
    picks, _ = choose(b, None, [pre], cfg)
    assert [(p.role, p.kind) for p in picks][0] == ("Best value", "prebuilt")
    assert any(p.role == "Cheapest" and p.kind == "parts" for p in picks)


def test_budget_counts_tax_when_asked(cfg):
    assert round(plan.cap(cfg), 2) == 1698.11 and plan.counted(1000, cfg) == 1060
    cfg["target"]["include_tax"] = False
    assert plan.cap(cfg) == 1800 and plan.counted(1000, cfg) == 1000


def test_searches_follow_settings(cfg):
    def words():
        return {t.keyword for t in plan.part_terms(cfg)}, {t.keyword for t in plan.prebuilt_terms(cfg)}
    p, q = words()
    assert "RX 7800 XT" in p and "RTX 4070" not in p and "7800 XT" in q
    cfg["target"].update(min_gpu_vram_gb=12, ram_gb=64, storage_tb=4, budget_usd=3000)
    p, q = words()
    assert "RTX 4070" in p and "RTX 5070" in q and "DDR5 64GB 2x32GB" in p and "4TB NVMe Gen4" in p
    assert max(t.price[1] for t in plan.prebuilt_terms(cfg)) == 3300
    cfg["target"].update(min_gpu_vram_gb=32)
    assert [t.keyword for t in plan.part_terms(cfg) if t.category == "gpu"] == ["RTX 5090"]


def test_lessons_from_live_listings(cfg):
    for c, t in [("gpu", "Water cooler for ASUS ROG Strix LC GeForce RTX 4090 OC 24GB GDDR6X Graphics Card"), ("gpu", "Original Fan from Gigabyte RTX 4090"),
                 ("case", "ATX Mainboard Bracket - Open Studio Chassis Frame"), ("case", "HYTE Y70 ATX Mid Tower Front Panel ONLY"),
                 ("cooler", "AM5 CPU Holder Corrective AntiBending Fixing Contact Frame Cooler"), ("cooler", "NM-M1-MP78, CPU Cooler Mounting-Kit")]:
        assert identify(c, t, cfg) is None
    assert identify("case", "DIYPC DIY-V3-ATX Black ATX Mid Tower Computer Case", cfg)
    b = identify("motherboard", "ASRock B650M-HDV/M.2 AM5 MicroATX", cfg, {"Number of Memory Slots": "2"})
    assert b[2]["dimm_slots"] == 2 and not meets_requirements("motherboard", b[2], cfg)[0]
    assert not identify("cpu", "N42608-003 AMD Ryzen 7 7700 8-Core", cfg)[2]["includes_cooler"]


def test_keyword_match():
    assert keyword_match("RTX 4060", "MSI GeForce RTX 4060 8GB") and not keyword_match("RTX 4060", "MSI RTX 4060 Ti 16GB")
    assert keyword_match("2TB NVMe Gen4", "Samsung 990 PRO 2TB PCIe 4.0 NVMe") and not keyword_match("2TB NVMe Gen4", "WD 1TB NVMe Gen4")
    assert keyword_match("32GB DDR4 RAM", "Corsair 32GB (2x16GB) DDR4 3200")


def test_gpu_brand_setting(parts, cfg):
    from dealhunter.leads import classify
    from dealhunter.prebuilt import judge
    gpus = {l.title: meets_requirements("gpu", l.specs, cfg)[0] for l in parts if l.category == "gpu"}
    assert gpus["XFX Radeon RX 7800 XT 16GB"] and gpus["Sapphire Radeon RX 9070 XT 16GB"]
    pre = mk("prebuilt", "Gaming PC RX 9070 XT", 1200)
    pre.specs = {"gpu": "RX 9070 XT", "cpu_known": True, "cpu": "Ryzen 7 7700X", "ram_gb": 32, "storage_tb": 1, "ssd_tb": 1}
    judge(pre, cfg)
    assert pre.verdict == "meets"
    assert classify("XFX Radeon RX 9070 XT 16GB Graphics Card $599", cfg)[0] == "gpu"

    cfg["requirements"]["gpu_brands"] = ["nvidia"]
    assert meets_requirements("gpu", next(l for l in parts if "9070" in l.title).specs, cfg) == (False, "not a brand you picked")
    gpu_terms = [t.keyword for t in plan.part_terms(cfg) if t.category == "gpu"]
    assert gpu_terms and all(k.startswith("RTX") for k in gpu_terms)
    assert all(k.startswith("RTX") for k in (t.keyword for t in plan.prebuilt_terms(cfg)))
    judge(pre, cfg)
    assert pre.verdict == "below" and "you picked NVIDIA only" in pre.reasons[0]
    assert classify("XFX Radeon RX 9070 XT 16GB Graphics Card $599", cfg) is None
    assert classify("Gaming PC Ryzen 7 RX 9070 XT 32GB RAM 1TB", cfg, system=True) in (None, ("sale", "", {}))
    b, _ = ladder(parts, cfg)
    assert b == [] or all(x.gpu.specs.get("nvidia") for x in b)

    cfg["requirements"]["gpu_brands"] = ["amd"]
    assert all(not k.startswith("RTX") for k in (t.keyword for t in plan.part_terms(cfg) if t.category == "gpu"))
    assert plan.gpu_brand("GeForce RTX 5080") == plan.gpu_brand("RTX 5080") == "nvidia" and plan.gpu_brand("Radeon RX 9070") == "amd"
