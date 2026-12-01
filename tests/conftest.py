import pytest
from dealhunter.catalog import identify
from dealhunter.config import load_config
from dealhunter.models import Listing

# Made-up listings (not real prices).
PARTS = [("gpu", "ASUS GeForce RTX 4070 12GB", 300), ("gpu", "XFX Radeon RX 7800 XT 16GB", 400), ("gpu", "Sapphire Radeon RX 9070 XT 16GB", 650),
         ("gpu", "EVGA GeForce RTX 3090 24GB", 350),
         ("cpu", "AMD Ryzen 5 7600 6-Core with Wraith Stealth", 180), ("cpu", "AMD Ryzen 7 9800X3D", 450), ("cpu", "AMD Ryzen 7 7700X", 170),
         ("motherboard", "MSI B650 GAMING PLUS WIFI AM5 ATX", 170), ("motherboard", "ASRock A620M-HDV AM5 Micro ATX", 80),
         ("ram", "CORSAIR VENGEANCE 32GB (2x16GB) DDR5 6000MHz CL30", 100),
         ("ssd", "WD_BLACK SN7100 1TB NVMe Gen4", 70), ("ssd", "Samsung 990 PRO 2TB PCIe 4.0 NVMe", 160),
         ("psu", "CORSAIR RM850e 850W 80 Plus Gold ATX 3.1 12V-2x6", 110),
         ("case", "Montech AIR 903 ATX Mid Tower Case", 80), ("case", "Cooler Master NR200P Mini-ITX Mini Tower Case", 60),
         ("cooler", "Thermalright Peerless Assassin CPU Air Cooler AM5", 35), ("cooler", "Wraith Stealth AM5 CPU Cooler", 18)]


def mk(cat="gpu", title="t", price=100, **kw):
    return Listing(cat, title, price, kw.pop("shipping", 0), "u", "now", condition_id=kw.pop("condition_id", "1000"), **kw)


def ident(cfg, c, t, p, i="x"):
    l = mk(c, t, p, item_id=str(i))
    l.model_key, l.model_name, l.specs = identify(c, t, cfg, {"Number of Memory Slots": "4"} if "B650" in t else None)
    l.perf = l.specs.get("perf")
    return l


@pytest.fixture
def cfg():
    c = load_config()
    c["location"]["tax_rate"] = 0.06      # the tests use a 6% example rate; config.yaml ships with 0
    return c


@pytest.fixture
def parts(cfg):
    return [ident(cfg, c, t, p, i) for i, (c, t, p) in enumerate(PARTS)]
