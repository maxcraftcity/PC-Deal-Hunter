from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any

CATEGORIES = ["gpu", "cpu", "motherboard", "ram", "ssd", "psu", "case", "cooler"]


@dataclass
class Listing:
    category: str                    # a part category, or "prebuilt"
    title: str
    price: float
    shipping: float
    url: str
    fetched_at: str
    item_id: str = ""
    condition: str = ""
    condition_id: str = ""
    seller: str = ""
    seller_feedback_pct: float | None = None
    seller_feedback_count: int | None = None
    auction: bool = False
    shipping_known: bool = True      # False until getItem supplies the cost
    group: str = ""                  # configurable listing this is an option of
    option: str = ""                 # chosen option of a configurable listing
    detail: dict | None = field(default=None, repr=False)
    model_key: str | None = None
    model_name: str | None = None
    specs: dict[str, Any] = field(default_factory=dict)
    perf: int | None = None          # GPU speed from gpu_table
    bids: int | None = None
    ends: str | None = None          # auction end time
    flag: str = ""                   # "check" = unusually cheap, "scam" = left out of builds
    verdict: str = ""                # prebuilts: meets / near / unverified / auction / below
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def total(self) -> float:        # item price + shipping
        return round(self.price + self.shipping, 2)

    @property
    def is_used(self) -> bool:
        return self.condition_id != "1000"
