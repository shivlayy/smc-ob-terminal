"""Yahoo parsing / polling tests use hand-made payloads in Yahoo's documented shape (test-only)."""
import asyncio, json, time
import httpx, pytest
from server.providers.base import ProviderError
from server.providers.yahoo import YahooProvider, parse_chart

NOW = 1_800_000_000


def payload(times, reg=None, nulls=()):
    n = len(times)
    q = {k: [100.0 + i for i in range(n)] for k in ("open", "high", "low", "close")}
    q["high"] = [x + 1 for x in q["high"]]; q["low"] = [x - 1 for x in q["low"]]
    q["volume"] = [10] * n
    for i in nulls:
        q["open"][i] = None
    meta = {"currentTradingPeriod": {"regular": reg}} if reg else {}
    return {"chart": {"result": [{"meta": meta, "timestamp": times, "indicators": {"quote": [q]}}], "error": None}}


def test_symbol_normalisation():
    p = YahooProvider()
    assert p.validate_symbol("nifty 50") == "^NSEI" and p.validate_symbol("NIFTY") == "^NSEI"
    assert p.validate_symbol("reliance") == "RELIANCE.NS" and p.validate_symbol("^NSEBANK") == "^NSEBANK"
    assert p.validate_symbol("AAPL") == "AAPL"
    with pytest.raises(ProviderError):
        p.validate_symbol("bad symbol!")


def test_closed_vs_forming_and_nulls_dropped():
    times = [NOW - 1800, NOW - 900, NOW - 120, NOW - 30]           # 15m bars: last two still open
    closed, forming = parse_chart(payload(times, nulls=(1,)), "15m", NOW)
    assert [c["time"] for c in closed] == [times[0]]               # null candle dropped, not invented
    assert forming["time"] == times[3]


def test_session_last_candle_closes_at_market_close():
    start = NOW - 600                                              # a 1h bar that would run past the close
    reg = {"start": NOW - 20000, "end": NOW - 60}
    closed, forming = parse_chart(payload([start], reg), "1h", NOW)
    assert len(closed) == 1 and forming is None


def test_daily_previous_day_closed_today_forming():
    reg = {"start": NOW - 3600, "end": NOW + 20000}
    closed, forming = parse_chart(payload([NOW - 90000, NOW - 3500], reg), "1d", NOW)
    assert len(closed) == 1 and forming["time"] == NOW - 3500


def test_yahoo_errors_become_friendly_messages():
    bad = {"chart": {"result": None, "error": {"code": "Not Found", "description": "No data found, symbol may be delisted"}}}
    with pytest.raises(ProviderError, match="delisted"):
        parse_chart(bad, "15m", NOW)

    async def run(status, body):
        t = httpx.MockTransport(lambda req: httpx.Response(status, json=body))
        return await YahooProvider(transport=t).history("^NSEI", "15m", 100)
    with pytest.raises(ProviderError, match="429"):
        asyncio.run(run(429, {}))
    with pytest.raises(ProviderError, match="delisted"):
        asyncio.run(run(404, bad))


def test_history_and_poll_stream_through_provider():
    now = int(time.time())                       # _fetch classifies candles against the real clock
    times = [now - 3600, now - 2700, now - 1800, now - 900, now - 120]
    seen = []
    def handler(req):
        seen.append(str(req.url))
        return httpx.Response(200, json=payload(times))
    prov = YahooProvider(transport=httpx.MockTransport(handler)); prov.poll = 2.0
    closed, forming = asyncio.run(prov.history("^NSEI", "15m", 1000))
    assert len(closed) == 4 and forming["time"] == times[4]
    assert "%5ENSEI" in seen[0] and "interval=15m" in seen[0]

    async def first_events():
        out = []
        async for c, is_closed in prov.stream("^NSEI", "15m", None):
            out.append((c and c["time"], is_closed))
            if len(out) == 6:
                break
        return out
    ev = asyncio.run(first_events())
    assert ev[0] == (None, False) and ev[-1] == (times[4], False)
    assert [e for e in ev if e[1]][-1][0] == times[3]
