"""Candle validation / normalisation helpers (provider independent)."""
from __future__ import annotations

import math

TF_SECONDS = {
    "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800,
    "1h": 3600, "2h": 7200, "4h": 14400, "1d": 86400, "1w": 604800,
}


def clean_candle(raw) -> dict | None:
    """Return a normalised candle dict or None if the data is missing/invalid."""
    try:
        t = int(raw["time"])
        o, h, l, c = (float(raw[k]) for k in ("open", "high", "low", "close"))
        v = float(raw.get("volume") or 0)
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if t <= 0 or not all(math.isfinite(x) for x in (o, h, l, c, v)):
        return None
    if min(o, h, l, c) <= 0 or h < l or h < max(o, c) - 1e-9 or l > min(o, c) + 1e-9:
        return None
    return {"time": t, "open": o, "high": h, "low": l, "close": c, "volume": v}


def normalise_series(rows) -> list[dict]:
    """Validate, sort ascending, and de-duplicate by time (last one wins)."""
    by_time = {}
    for r in rows:
        c = clean_candle(r)
        if c:
            by_time[c["time"]] = c
    return [by_time[k] for k in sorted(by_time)]
