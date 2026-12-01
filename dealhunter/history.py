"""Prices the app has seen: totals from each comparison, and the price of every part model in every search, day by day,
so it can show changes and say whether a price is good. Never allowed to break a search."""
from __future__ import annotations

import sqlite3
import statistics
from datetime import date, timedelta

from .models import CATEGORIES

KEEP_DAYS = 365          # model prices older than this are deleted
WINDOW = 30              # days that "usual" and "low" look back over
MIN_DAYS = 5             # fewer days of data than this: no badge and no sparkline
UNDER_USUAL = 5          # a price must be at least this many percent under the usual one to say so


class History:
    def __init__(self, path):
        self.path = path

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path)
        db.execute("CREATE TABLE IF NOT EXISTS compare_totals (run_at TEXT, kind TEXT, total REAL, title TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS model_prices (day TEXT, model_key TEXT, category TEXT, cond TEXT /* new|used */, "
                   "low REAL, median REAL, n INTEGER, PRIMARY KEY(day, model_key, cond))")
        return db

    def _use(self, work, fallback=None):
        """Run work(db) and save. A damaged file is set aside and started again; any other trouble returns fallback."""
        for attempt in range(2):
            try:
                db = self._open()
                try:
                    out = work(db)
                    db.commit()
                    return out
                finally:
                    db.close()
            except sqlite3.DatabaseError as e:
                if attempt or "not a database" not in str(e) and "malformed" not in str(e):
                    return fallback
                try:                              # damaged file: set it aside and start again
                    self.path.replace(self.path.with_suffix(".damaged"))
                except OSError:
                    return fallback
            except OSError:
                return fallback
        return fallback

    def swap(self, run_at: str, kind: str, total: float, title: str):
        """Record a total and return the previous one (or None)."""
        def work(db):
            prev = db.execute("SELECT total FROM compare_totals WHERE kind=? ORDER BY rowid DESC LIMIT 1", (kind,)).fetchone()
            db.execute("INSERT INTO compare_totals VALUES (?,?,?,?)", (run_at, kind, total, title))
            return prev[0] if prev else None
        return self._use(work)

    def record_prices(self, listings, day: str | None = None) -> int:
        """Save the prices (price + shipping) of listings that passed the filters: one row per model, condition and day,
        keeping the day's lowest price and the latest median. Returns how many models were saved (0 if it couldn't)."""
        try:
            today = date.fromisoformat(day) if day else date.today()
            groups: dict[tuple[str, str], tuple[str, list[float]]] = {}
            for l in listings:
                if not l.model_key or l.category not in CATEGORIES or l.auction or not l.shipping_known or l.flag == "scam" or not l.total > 0:
                    continue                      # bids aren't prices, and implausibly cheap listings would fake a low
                groups.setdefault((l.model_key, "used" if l.is_used else "new"), (l.category, []))[1].append(l.total)
            rows = [(today.isoformat(), key, cat, cond, min(t), round(statistics.median(t), 2), len(t)) for (key, cond), (cat, t) in groups.items()]
        except Exception:  # noqa: BLE001 - never break a search
            return 0

        def work(db):
            db.executemany("INSERT INTO model_prices VALUES (?,?,?,?,?,?,?) ON CONFLICT(day, model_key, cond) DO UPDATE SET "
                           "low=min(low, excluded.low), median=excluded.median, n=excluded.n, category=excluded.category", rows)
            db.execute("DELETE FROM model_prices WHERE day < ?", ((today - timedelta(days=KEEP_DAYS)).isoformat(),))
            return len(rows)
        return self._use(work, 0)

    def stats(self, model_key: str, cond: str, days: int = WINDOW, today: str | None = None) -> dict | None:
        """Over the last `days` days: the lowest price, the usual price (median of the daily medians), how many days the model
        was seen, and its lowest price each day. None if it wasn't seen. cond: "new", "used", or "any" (both together)."""
        try:
            end = date.fromisoformat(today) if today else date.today()
        except (TypeError, ValueError):
            return None
        start = end - timedelta(days=days - 1)
        both = cond == "any"
        rows = self._use(lambda db: db.execute(
            "SELECT day, MIN(low), AVG(median) FROM model_prices WHERE model_key=? AND (? OR cond=?) AND day BETWEEN ? AND ? "
            "GROUP BY day ORDER BY day", (model_key, both, cond, start.isoformat(), end.isoformat())).fetchall(), [])
        if not rows:
            return None
        return {"low": min(r[1] for r in rows), "median": round(statistics.median(r[2] for r in rows), 2), "days": len(rows),
                "window": days, "today": end.isoformat(), "series": [[r[0], r[1]] for r in rows]}


def badge(total, s: dict | None) -> str:
    """"30-day low", "12% under usual", or "" when the price isn't special or there are too few days of data to say."""
    if not s or s["days"] < MIN_DAYS or not isinstance(total, (int, float)) or total <= 0:
        return ""
    if total <= s["low"] + 0.005:
        return f"{s['window']}-day low"
    pct = int((s["median"] - total) / s["median"] * 100)      # rounded down, so it never overstates
    return f"{pct}% under usual" if pct >= UNDER_USUAL else ""


def view(s: dict | None, total=None) -> dict | None:
    """What the window draws: a badge for this price and the daily lows. None until there are MIN_DAYS days of prices."""
    if not s or s["days"] < MIN_DAYS:
        return None
    return {"badge": badge(total, s) if total is not None else "", "low": s["low"], "usual": s["median"], "days": s["days"],
            "window": s["window"], "today": s["today"], "series": s["series"]}


def add_history(rows: list[dict], hist: History, today: str | None = None) -> None:
    """Give each part row (a listing as plain data) its price history once there are enough days: a badge and the daily lows."""
    seen: dict[tuple[str, str], dict | None] = {}
    for d in rows:
        key = d.get("model_key")
        if not key or d.get("category") not in CATEGORIES or d.get("auction"):
            continue
        cond = "new" if d.get("condition_id") == "1000" else "used"
        if (key, cond) not in seen:
            seen[(key, cond)] = hist.stats(key, cond, today=today)
        v = view(seen[(key, cond)], d.get("total"))
        if v:
            d["history"] = v
