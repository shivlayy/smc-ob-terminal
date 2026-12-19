import datetime as dt
from zoneinfo import ZoneInfo
from server.providers.dhan import aggregate, bucket_end, bucket_start, session_bounds

IST = ZoneInfo("Asia/Kolkata")


def ist(h, m, d=15):   # a Tuesday
    return int(dt.datetime(2026, 12, d, h, m, tzinfo=IST).timestamp())


def test_buckets_anchor_at_nse_open():
    assert bucket_start(ist(9, 15), 3600) == ist(9, 15)
    assert bucket_start(ist(10, 14), 3600) == ist(9, 15)
    assert bucket_start(ist(10, 15), 3600) == ist(10, 15)
    assert bucket_start(ist(9, 29), 900) == ist(9, 15)
    assert bucket_start(ist(9, 30), 900) == ist(9, 30)


def test_outside_session_is_ignored_and_last_bucket_truncates_at_close():
    assert bucket_start(ist(9, 14), 60) is None
    assert bucket_start(ist(15, 30), 60) is None
    last = bucket_start(ist(15, 20), 3600)
    assert last == ist(15, 15) and bucket_end(last, 3600) == ist(15, 30)


def test_aggregate_1m_to_5m():
    mins = [{"time": ist(9, 15 + i), "open": 100 + i, "high": 101 + i, "low": 99 + i,
             "close": 100.5 + i, "volume": 10} for i in range(10)]
    out = aggregate(mins, 300)
    assert len(out) == 2
    assert out[0]["open"] == 100 and out[0]["close"] == 104.5
    assert out[0]["high"] == 105 and out[0]["low"] == 99 and out[0]["volume"] == 50
    assert out[1]["time"] == ist(9, 20)
