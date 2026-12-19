"""
Lifecycle tracker around the user's ORIGINAL, UNMODIFIED `TMFEngine` (engine.py).

The engine decides everything: when an order block exists, its price zone, when
it is "Broken", and when the max-zone cap removes it. This wrapper only *observes*
the engine's zone list before/after each closed candle so the website can learn
things the engine does not store:

  * detected_time   - the closed candle on which the engine created the zone
  * mitigated_time  - the closed candle on which the engine flipped it to "Broken"
  * evicted         - the engine's own max-zone trimming removed it

No detection condition is re-implemented or altered here.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Optional

from engine import TMFEngine  # the user's original file, copied byte-for-byte

OB_SIDES = {"Bull OB": "bull", "Bear OB": "bear"}
MAX_RECORDS = 2000


@dataclass
class OBRecord:
    id: int
    side: str                      # "bull" | "bear"
    kind: str                      # "Bull OB" | "Bear OB" (engine's own label)
    low: float
    high: float
    origin_time: int               # candle that forms the zone (zone starts here)
    detected_time: int             # closed candle where the engine created it
    status: str = "active"         # active | mitigated | evicted
    mitigated_time: Optional[int] = None


class OBTracker:
    def __init__(self, left_bars=20, right_bars=5, max_zones=10, ob_threshold=0.30):
        self.engine = TMFEngine(left_bars, right_bars, max_zones, ob_threshold)
        self._records: list[tuple[OBRecord, object]] = []   # (record, engine Zone)
        self._seen: set[tuple[str, object]] = set()          # (kind, origin_time)
        self._next_id = 1
        self.candles_analysed = 0

    # ------------------------------------------------------------------ feed
    def feed(self, candle: dict) -> bool:
        """Feed ONE CLOSED candle. Returns True when any order block changed."""
        t = int(candle["time"])
        self.engine.update({
            "open": candle["open"], "high": candle["high"],
            "low": candle["low"], "close": candle["close"],
            "volume": candle.get("volume", 0), "timestamp": t,
        })
        self.candles_analysed += 1
        changed = False
        live = {id(z) for z in self.engine.zones}

        # 1) existing records: mitigated by the engine, or trimmed away by it
        for rec, zone in self._records:
            if rec.status != "active":
                continue
            if id(zone) not in live:
                rec.status = "evicted"
                changed = True
            elif zone.state == "Broken":
                rec.status, rec.mitigated_time = "mitigated", t
                changed = True

        # 2) zones the engine created on this candle
        known = {id(z) for _, z in self._records}
        for zone in self.engine.zones:
            side = OB_SIDES.get(zone.kind)
            if side is None or id(zone) in known:
                continue
            key = (zone.kind, zone.created_at)
            if key in self._seen:          # display-level de-dupe by origin candle
                continue
            self._seen.add(key)
            rec = OBRecord(self._next_id, side, zone.kind, float(zone.low), float(zone.high),
                           int(zone.created_at), t)
            self._next_id += 1
            if zone.state == "Broken":     # engine created it and broke it on the same candle
                rec.status, rec.mitigated_time = "mitigated", t
            self._records.append((rec, zone))
            changed = True

        if len(self._records) > MAX_RECORDS:
            keep = [r for r in self._records if r[0].status == "active"]
            rest = [r for r in self._records if r[0].status != "active"]
            self._records = (rest[-(MAX_RECORDS - len(keep)):] if len(keep) < MAX_RECORDS else []) + keep
            self._records.sort(key=lambda r: r[0].id)
        return changed

    # ---------------------------------------------------------------- output
    def zones(self, include_evicted: bool = False) -> list[dict]:
        return [asdict(r) for r, _ in self._records
                if include_evicted or r.status != "evicted"]
