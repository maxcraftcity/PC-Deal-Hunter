"""510 deliberately tricky titles, descriptions and options collected during review."""
import json
from pathlib import Path

import pytest
from .conftest import mk
from dealhunter.catalog import identify
from dealhunter.compat import meets_requirements
from dealhunter.config import load_config
from dealhunter.filters import bad_text
from dealhunter.prebuilt import judge, parse_specs
from dealhunter.search import guess_category

CFG = load_config()
CASES = json.loads((Path(__file__).parent / "data" / "corpus.json").read_text())


def pre(title, d, price, option="", options=None):
    l = mk("prebuilt", title, price, option=option)
    l.specs, l.notes = parse_specs(title, CFG["gpu_table"], d, options)
    judge(l, CFG)
    return l, bad_text(l, CFG, d)


def actual(x):
    k, cat, t, d = x["kind"], x["category"], x["title"], x["details"] or None
    if k == "identify":
        i = identify(cat, t, CFG, d)
        b = bad_text(mk(cat, t), CFG)
        return {"use": bool(i) and meets_requirements(cat, i[2], CFG)[0] and not b, "key": i and i[0], **(i[2] if i else {})}
    if k == "prebuilt":
        l, b = pre(t, d, 1500)
        return {**l.specs, "verdict": "rejected" if b else l.verdict}
    if k == "option":
        base, o = t.split(" || option: ")
        l, b = pre(base, d, 1278, o, {"CHOOSE YOUR GPU": o})
        return {"gpu": None if b else l.specs["gpu"]}
    if k == "filter":
        return {"reject": bool(bad_text(mk(cat, t, 600, condition_id="3000"), CFG, d))}
    return guess_category(t, CFG)


@pytest.mark.parametrize("x", CASES, ids=lambda x: f"{x['kind']}-{x['title'][:40]}")
def test_case(x):
    a, e = actual(x), x["expected"]
    assert {k: a.get(k) for k in e} == e if isinstance(e, dict) else a == e
