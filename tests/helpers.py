"""Synthetic candles used ONLY to verify plumbing in tests (never shipped in the app)."""
T0 = 1_700_000_000


def bar(i, o, *, bearish=False, hi=None, lo=None):
    c = o - 0.05 if bearish else o + 0.05
    h = hi if hi is not None else max(o, c) + 0.05
    l = lo if lo is not None else min(o, c) - 0.05
    return {"time": T0 + i * 60, "open": o, "high": h, "low": l, "close": c, "volume": 1.0}


def bull_scenario(start_index, level, bear_at=11):
    """31 flat bars at `level` (one bearish candle `bear_at` bars before the trigger bar's
    offset window), then an open that jumps +1%. Returns (bars, trigger_index, ob_index)."""
    bars = []
    ob_index = start_index + 20
    for k in range(31):
        i = start_index + k
        bars.append(bar(i, level, bearish=(i == ob_index)))
    trig = start_index + 31
    bars.append(bar(trig, level * 1.01))
    return bars, trig, ob_index
