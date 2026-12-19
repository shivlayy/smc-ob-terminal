from server.ob_tracker import OBTracker
from tests.helpers import bar, bull_scenario, T0


def run(tracker, bars):
    for b in bars:
        tracker.feed(b)


def test_bullish_ob_detected_by_original_engine_rules():
    t = OBTracker()
    bars, trig, ob = bull_scenario(0, 100.0)
    run(t, bars)
    zones = t.zones()
    assert [z["side"] for z in zones] == ["bull"]
    z = zones[0]
    assert z["kind"] == "Bull OB" and z["status"] == "active"
    assert z["origin_time"] == T0 + ob * 60          # the bearish candle found at offsets 4..15
    assert z["detected_time"] == T0 + trig * 60      # the candle where open crossed +0.3%
    assert z["low"] == bars[ob]["low"] and z["high"] == bars[ob]["high"]


def test_no_signal_without_trigger():
    t = OBTracker()
    run(t, [bar(i, 100.0, bearish=(i == 20)) for i in range(60)])
    assert t.zones() == []


def test_bearish_ob_mirrors():
    t = OBTracker()
    bars = []
    for k in range(31):                                   # flat, with one BULLISH candle at index 20
        o = 100.0
        c = o + 0.05 if k == 20 else o - 0.05
        bars.append({"time": T0 + k * 60, "open": o, "high": o + 0.1, "low": o - 0.1, "close": c, "volume": 1})
    bars.append({"time": T0 + 31 * 60, "open": 99.0, "high": 99.1, "low": 98.9, "close": 98.95, "volume": 1})
    run(t, bars)
    zs = t.zones()
    assert [z["side"] for z in zs] == ["bear"]
    assert zs[0]["origin_time"] == T0 + 20 * 60


def test_mitigation_recorded_when_engine_breaks_zone():
    t = OBTracker()
    bars, trig, ob = bull_scenario(0, 100.0)
    run(t, bars)
    zone_low = t.zones()[0]["low"]
    t.feed(bar(trig + 1, 101.0, lo=zone_low - 0.5))       # wick through the zone low
    z = t.zones()[0]
    assert z["status"] == "mitigated" and z["mitigated_time"] == T0 + (trig + 1) * 60


def test_engine_cap_marks_old_zone_evicted_and_hides_it():
    t = OBTracker(max_zones=1)
    b1, trig1, ob1 = bull_scenario(0, 100.0)
    b2, trig2, ob2 = bull_scenario(trig1 + 1, 101.0)      # second, non-overlapping zone
    run(t, b1 + b2)
    assert len(t._records) == 2
    statuses = {r.origin_time: r.status for r, _ in t._records}
    assert statuses[T0 + ob1 * 60] == "evicted"
    assert statuses[T0 + ob2 * 60] == "active"
    assert [z["origin_time"] for z in t.zones()] == [T0 + ob2 * 60]


def test_closed_candles_only_means_identical_result_every_time():
    bars, *_ = bull_scenario(0, 100.0)
    a, b = OBTracker(), OBTracker()
    run(a, bars); run(b, bars)
    assert a.zones() == b.zones()
