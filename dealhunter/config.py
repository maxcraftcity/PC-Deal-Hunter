"""Load config.yaml and .env."""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

import sys

ROOT = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))


def app_version() -> str:
    """From the VERSION file, which build_app.sh also writes into the app's Info.plist."""
    try:
        v = (ROOT / "VERSION").read_text().strip()
    except OSError:
        return ""
    return v if re.fullmatch(r"\d+\.\d+\.\d+", v) else ""


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    load_dotenv(ROOT / ".env")
    p = Path(path) if path else ROOT / "config.yaml"
    with open(p) as fh:
        cfg = yaml.safe_load(fh) or {}
    cfg["_root"] = str(ROOT)
    return cfg

