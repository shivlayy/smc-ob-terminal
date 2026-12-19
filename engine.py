from dataclasses import dataclass, asdict
import math

@dataclass
class Zone:
    kind: str
    low: float
    high: float
    created_at: object
    state: str = "Active"

class TMFEngine:
    """
    Port of the uploaded S/R_OB[TMF] core:
    - Pine pivot high/low uses left=barback (20 intraday, 40 daily/weekly) and right=highlow.
    - Support/resistance zone thickness is 25% of the pivot candle range.
    - OB trigger: (open - open[4]) / open[5] * 100 crosses +/- threshold.
    - OB candle search: first opposite-colour candle in offsets 4..15.
    """
    def __init__(self, left_bars=20, right_bars=5, max_zones=10, ob_threshold=0.30):
        self.left = int(left_bars)
        self.right = int(right_bars)
        self.max_zones = int(max_zones)
        self.threshold = float(ob_threshold)
        self.bars = []
        self.zones = []

    def update(self, bar):
        b = {k: bar[k] for k in ("open","high","low","close")}
        b["volume"] = bar.get("volume", 0)
        b["timestamp"] = bar.get("timestamp")
        self.bars.append(b)
        if len(self.bars) > 3000:
            self.bars = self.bars[-3000:]
        i = len(self.bars) - 1
        # Confirm pivots only after right-bars have elapsed, matching ta.pivothigh/low.
        p = i - self.right
        if p >= self.left:
            window = self.bars[p-self.left:p+self.right+1]
            pivot = self.bars[p]
            if pivot["high"] == max(x["high"] for x in window):
                self._add_sr("Resistance", pivot, i)
            if pivot["low"] == min(x["low"] for x in window):
                self._add_sr("Support", pivot, i)
        self._check_order_block(i)
        self._update_states(b)

    def _add_sr(self, kind, bar, idx):
        rng = max(0.0, bar["high"] - bar["low"])
        if kind == "Resistance":
            low, high = bar["high"] - rng/4.0, bar["high"]
        else:
            low, high = bar["low"], bar["low"] + rng/4.0
        if high <= low: return
        if any(z.kind == kind and not (high < z.low or low > z.high) for z in self.zones):
            return
        self.zones.append(Zone(kind, low, high, bar.get("timestamp")))
        self._trim(kind)

    def _check_order_block(self, i):
        if i < 15: return
        bars = self.bars
        prev = bars[i-1]
        cur = bars[i]
        def ob_at(k):
            if k < 5 or bars[k-5]["open"] == 0: return 0.0
            return (bars[k]["open"] - bars[k-4]["open"]) / bars[k-5]["open"] * 100.0
        old, new = ob_at(i-1), ob_at(i)
        bearish_trigger = old >= -self.threshold and new < -self.threshold
        bullish_trigger = old <= self.threshold and new > self.threshold
        if bearish_trigger:
            # Pine searches offsets 4..15 for first bullish candle for bearish OB zone.
            for offset in range(4, 16):
                c = bars[i-offset]
                if c["close"] > c["open"]:
                    self._add_ob("Bear OB", c, i)
                    break
        if bullish_trigger:
            # Pine searches offsets 4..15 for first bearish candle for bullish OB zone.
            for offset in range(4, 16):
                c = bars[i-offset]
                if c["close"] < c["open"]:
                    self._add_ob("Bull OB", c, i)
                    break

    def _add_ob(self, kind, bar, idx):
        low, high = float(bar["low"]), float(bar["high"])
        if any(z.kind == kind and not (high < z.low or low > z.high) for z in self.zones):
            return
        self.zones.append(Zone(kind, low, high, bar.get("timestamp")))
        self._trim(kind)

    def _trim(self, kind):
        matching = [z for z in self.zones if z.kind == kind and z.state == "Active"]
        while len(matching) > self.max_zones:
            oldest = matching.pop(0)
            self.zones.remove(oldest)

    def _update_states(self, bar):
        for z in self.zones:
            if z.state != "Active": continue
            if z.kind in ("Resistance", "Bear OB") and bar["high"] >= z.high:
                z.state = "Broken"
            elif z.kind in ("Support", "Bull OB") and bar["low"] <= z.low:
                z.state = "Broken"

    def describe(self, price):
        active = [z for z in self.zones if z.state == "Active"]
        supports = [z for z in active if z.kind == "Support"]
        resistances = [z for z in active if z.kind == "Resistance"]
        bull = [z for z in active if z.kind == "Bull OB"]
        bear = [z for z in active if z.kind == "Bear OB"]

        def nearest(zs):
            if not zs: return None, None
            z = min(zs, key=lambda x: min(abs(price-x.low), abs(price-x.high), 0 if x.low <= price <= x.high else 1e99))
            level = (z.low + z.high)/2
            return level, abs(price-level)/price*100 if price else None

        s, sd = nearest(supports)
        r, rd = nearest(resistances)
        b, bd = nearest(bull)
        br, brd = nearest(bear)
        candidates = [(sd, "Near Support"), (rd, "Near Resistance"), (bd, "Bull OB Nearby"), (brd, "Bear OB Nearby")]
        candidates = [(d, label) for d, label in candidates if d is not None]
        distance, status = min(candidates, default=(None, "No nearby zone"), key=lambda x:x[0])
        # Mark nearby only inside 0.35% band; otherwise show neutral.
        if distance is not None and distance > 0.35:
            status = "No nearby zone"
        broken = [z.kind for z in self.zones if z.state == "Broken"]
        if status == "No nearby zone":
            if "Support" in broken: status = "Support Broken"
            elif "Resistance" in broken: status = "Resistance Broken"
        return {
            "status": status,
            "nearest_support": round(s, 2) if s is not None else None,
            "support_distance_pct": round(sd, 3) if sd is not None else None,
            "nearest_resistance": round(r, 2) if r is not None else None,
            "resistance_distance_pct": round(rd, 3) if rd is not None else None,
            "bull_ob_mid": round(b, 2) if b is not None else None,
            "bear_ob_mid": round(br, 2) if br is not None else None,
            "distance_pct": round(distance, 3) if distance is not None else None,
            "active_zones": len(active),
        }
