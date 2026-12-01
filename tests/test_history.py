"""Price history per model (Phase 4): the daily rollup, the 365-day cleanup, the 30-day stats, the badges, and damaged files."""
import sqlite3
from datetime import date, timedelta

import pytest

from dealhunter.history import History, add_history, badge
from .conftest import mk

TODAY = date(2026, 11, 30)


def day(n):
    """n days before TODAY, as text."""
    return (TODAY - timedelta(days=n)).isoformat()


def gpu(price, key="rx-9070-xt", ship=0, **kw):
    return mk("gpu", "card", price, shipping=ship, model_key=key, **kw)


def rows(h, sql="SELECT day, model_key, category, cond, low, median, n FROM model_prices ORDER BY day, model_key, cond"):
    return sqlite3.connect(h.path).execute(sql).fetchall()


@pytest.fixture
def h(tmp_path):
    return History(tmp_path / "price_history.sqlite")


def test_daily_rollup_keeps_the_lowest_low_and_the_latest_median(h):
    assert h.record_prices([gpu(600), gpu(640, ship=10), gpu(700)], day(0)) == 1
    assert rows(h) == [(day(0), "rx-9070-xt", "gpu", "new", 600, 650, 3)]           # price + shipping
    h.record_prices([gpu(620), gpu(630)], day(0))                                  # a later search the same day
    assert rows(h) == [(day(0), "rx-9070-xt", "gpu", "new", 600, 625, 2)]
    h.record_prices([gpu(580)], day(0))
    assert rows(h)[0][4:] == (580, 580, 1)
    h.record_prices([gpu(610)], day(1))                                            # another day is another row
    assert len(rows(h)) == 2


def test_only_real_prices_of_known_parts_are_saved(h):
    keep = [gpu(500), gpu(450, condition_id="3000"), gpu(470, condition_id="2030"), mk("ram", "kit", 90, model_key="ddr5-32gb")]
    skip = [gpu(100, auction=True), gpu(200, flag="scam"), gpu(300, shipping_known=False), mk("gpu", "card", 400),
            mk("prebuilt", "pc", 1500, model_key="x"), gpu(0)]
    assert h.record_prices(keep + skip, day(0)) == 3
    assert [r[1:] for r in rows(h)] == [("ddr5-32gb", "ram", "new", 90, 90, 1), ("rx-9070-xt", "gpu", "new", 500, 500, 1),
                                        ("rx-9070-xt", "gpu", "used", 450, 460, 2)]       # refurbished counts as used


def test_rows_older_than_365_days_are_deleted(h):
    for n in (400, 366, 365, 10):
        h.record_prices([gpu(500 + n)], day(n))
    h.record_prices([gpu(500)], day(0))
    assert [r[0] for r in rows(h)] == [day(365), day(10), day(0)]


def test_stats_over_30_days(h):
    for n, lows in ((40, [300]), (29, [520, 560]), (10, [500]), (3, [540, 600]), (0, [530])):
        h.record_prices([gpu(p) for p in lows], day(n))
    h.record_prices([gpu(100, condition_id="3000")], day(1))                      # used prices are kept apart
    s = h.stats("rx-9070-xt", "new", today=day(0))
    # usual = the median of the daily medians 540, 500, 570 and 530
    assert s == {"low": 500, "median": 535, "days": 4, "window": 30, "today": day(0),
                 "series": [[day(29), 520], [day(10), 500], [day(3), 540], [day(0), 530]]}
    assert h.stats("rx-9070-xt", "used", today=day(0))["low"] == 100
    assert h.stats("rtx-5090", "new", today=day(0)) is None
    assert h.stats("rx-9070-xt", "new", today="junk") is None


def stats(days, low=500, median=600):
    return {"low": low, "median": median, "days": days, "window": 30}


@pytest.mark.parametrize("total,s,want", [
    (500, stats(5), "30-day low"),                   # at the low, with exactly 5 days of data
    (480, stats(9), "30-day low"),                   # under it
    (500, stats(4), ""),                             # 4 days isn't enough to say anything
    (520, stats(4), ""),
    (528, stats(5), "12% under usual"),              # (600 - 528) / 600 = 12%
    (530.01, stats(5), "11% under usual"),           # 11.66%, rounded down so it never overstates
    (570, stats(5), "5% under usual"),               # the smallest that's worth saying
    (571, stats(5), ""),                             # 4.8%
    (600, stats(5), ""),                             # usual
    (700, stats(5), ""),                             # above usual: no badge, never a scolding one
    (500, None, ""), (0, stats(9), ""), (None, stats(9), ""),
])
def test_badge_thresholds(total, s, want):
    assert badge(total, s) == want


def test_rows_get_history_only_with_5_days(h):
    for n in range(4):
        h.record_prices([gpu(600 - n * 10), gpu(560, condition_id="3000")], day(n))
    part = lambda total, **kw: {"model_key": "rx-9070-xt", "category": "gpu", "condition_id": "1000", "total": total, **kw}
    r = [part(560)]
    add_history(r, h, today=day(0))
    assert "history" not in r[0]                                                     # 4 days: nothing yet
    h.record_prices([gpu(620)], day(4))
    r = [part(575), part(600), part(520, auction=True), part(600, condition_id="3000"), {"category": "gpu", "total": 1},
         part(1, category="prebuilt")]
    add_history(r, h, today=day(0))
    assert r[0]["history"]["badge"] == "" and r[0]["history"]["low"] == 570 and r[0]["history"]["days"] == 5
    assert [p[0] for p in r[0]["history"]["series"]] == [day(n) for n in (4, 3, 2, 1, 0)] and r[0]["history"]["today"] == day(0)
    assert r[1]["history"]["badge"] == "" and r[1]["history"]["usual"] == 590       # 575 and 600 against a usual 590: nothing to say
    assert "history" not in r[2] and "history" not in r[4] and "history" not in r[5]
    assert "history" not in r[3]                                                     # used: only 4 days of used prices
    r = [part(570), part(560), part(540), part(571)]                              # the 30-day low is 570
    add_history(r, h, today=day(0))
    assert [x["history"]["badge"] for x in r] == ["30-day low", "30-day low", "30-day low", ""]


def test_damaged_database_is_set_aside(h):
    h.path.write_bytes(b"this is not a database" * 100)
    assert h.record_prices([gpu(500)], day(0)) == 1
    assert h.path.with_suffix(".damaged").exists() and rows(h)[0][4] == 500
    h.path.write_bytes(b"\0" * 4096)
    assert h.stats("rx-9070-xt", "new", today=day(0)) is None                       # read again from a fresh start
    assert h.record_prices([gpu(510)], day(0)) == 1 and h.swap("t", "parts", 1, "x") is None


def test_trouble_never_raises(h, tmp_path):
    db = sqlite3.connect(h.path)
    db.execute("CREATE TABLE model_prices (something TEXT)")                         # an older or foreign layout
    db.commit()
    db.close()
    assert h.record_prices([gpu(500)], day(0)) == 0 and h.stats("rx-9070-xt", "new", today=day(0)) is None
    blocked = History(tmp_path / "file" / "price_history.sqlite")
    (tmp_path / "file").write_text("a file where the folder should be")
    assert blocked.record_prices([gpu(500)], day(0)) == 0 and blocked.stats("x", "new") is None
    assert h.record_prices([object()], day(0)) == 0 and h.record_prices([gpu(500)], "not a day") == 0
    add_history([{"model_key": "rx-9070-xt", "category": "gpu", "total": "junk"}], blocked)
