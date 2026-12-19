"""
Yahoo Finance (free, no account / API key) for NSE indices and stocks.

Uses Yahoo's public chart endpoint. It is UNOFFICIAL: it can rate-limit (HTTP 429) or change
without notice, and NSE data can be delayed. There is no free official push feed, so "live"
means polling the latest candles every few seconds (YAHOO_POLL_SECONDS, default 5).

Feeds the same unmodified engine through the same hub as every other provider.
"""
from __future__ import annotations

import asyncio
import os
import re
import time
from urllib.parse import quote

import httpx

from scanner_service import NIFTY50                      # the user's own NIFTY 50 list

from ..candles import TF_SECONDS, normalise_series
from .base import Provider, ProviderError

BASE = "https://query1.finance.yahoo.com/v8/finance/chart/"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
           "Accept": "application/json"}
# our timeframe -> (Yahoo interval, range for full history, range for live polling)
TF_MAP = {
    "1m": ("1m", "5d", "1d"), "5m": ("5m", "1mo", "1d"), "15m": ("15m", "1mo", "1d"),
    "30m": ("30m", "1mo", "1d"), "1h": ("60m", "3mo", "5d"), "1d": ("1d", "2y", "5d"),
}
ALIASES = {"NIFTY": "^NSEI", "NIFTY50": "^NSEI", "NIFTY 50": "^NSEI", "BANKNIFTY": "^NSEBANK",
           "NIFTYBANK": "^NSEBANK", "SENSEX": "^BSESN"}
NIFTY_SET = {s.upper() for s in NIFTY50}


def parse_chart(payload, tf: str, now: float) -> tuple[list[dict], dict | None]:
    """Yahoo chart JSON -> (closed candles ascending, forming candle or None)."""
    chart = (payload or {}).get("chart") or {}
    if chart.get("error"):
        e = chart["error"]
        raise ProviderError(f"Yahoo Finance: {e.get('description') or e.get('code')}")
    res = (chart.get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        raise ProviderError("Yahoo Finance returned no candles for this symbol/timeframe.")
    quote_ = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    cols = {k: quote_.get(k) or [] for k in ("open", "high", "low", "close", "volume")}
    pick = lambda k, i: cols[k][i] if i < len(cols[k]) else None
    rows = [{"time": t, "open": pick("open", i), "high": pick("high", i), "low": pick("low", i),
             "close": pick("close", i), "volume": pick("volume", i)}
            for i, t in enumerate(res["timestamp"])]
    candles = normalise_series(rows)                     # drops Yahoo's null/invalid candles
    reg = ((res.get("meta") or {}).get("currentTradingPeriod") or {}).get("regular") or {}
    rs, re_ = reg.get("start"), reg.get("end")
    tfsec = TF_SECONDS[tf]
    closed, forming = [], None
    for c in candles:
        start = c["time"]
        if tf == "1d":
            done = (rs and start < rs) or (re_ and now >= re_) or now >= start + tfsec
        else:
            end = start + tfsec
            if rs and re_ and rs <= start < re_:
                end = min(end, re_)                      # last candle of the session ends at the close
            done = now >= end
        if done:
            closed.append(c)
        else:
            forming = c
    return closed, forming


class YahooProvider(Provider):
    id = "yahoo"
    label = "NSE · Yahoo Finance (free, may be delayed)"
    timezone = "Asia/Kolkata"
    timeframes = list(TF_MAP)
    symbols = ["^NSEI", "^NSEBANK"] + list(NIFTY50)
    note = ("Free Yahoo data: unofficial, can be delayed or rate-limited. ^NSEI = NIFTY 50 index; "
            "stocks are NSE (.NS added for you). Live = polling every few seconds.")

    def __init__(self, transport=None):
        self.transport = transport
        self.poll = max(2.0, float(os.getenv("YAHOO_POLL_SECONDS", "5")))

    def validate_symbol(self, symbol):
        s = (symbol or "").strip().upper()
        if s in ALIASES:
            return ALIASES[s]
        if not re.fullmatch(r"[A-Z0-9.^=&\-]{1,20}", s):
            raise ProviderError("Enter a Yahoo symbol such as ^NSEI, NIFTY or RELIANCE", "bad_request")
        return s + ".NS" if s in NIFTY_SET else s

    def _client(self):
        return httpx.AsyncClient(timeout=15, headers=HEADERS, transport=self.transport, follow_redirects=True)

    async def _fetch(self, client, symbol, tf, rng):
        interval = TF_MAP[tf][0]
        try:
            r = await client.get(BASE + quote(symbol, safe=""),
                                 params={"interval": interval, "range": rng, "includePrePost": "false"})
        except httpx.HTTPError as e:
            raise ProviderError(f"Cannot reach Yahoo Finance: {e}") from e
        if r.status_code == 429:
            raise ProviderError("Yahoo Finance is rate-limiting requests (HTTP 429). Wait a minute and retry.")
        try:
            payload = r.json()
        except ValueError:
            raise ProviderError(f"Yahoo Finance returned an unreadable response (HTTP {r.status_code})")
        if r.status_code != 200 and not (payload.get("chart") or {}).get("error"):
            raise ProviderError(f"Yahoo Finance error (HTTP {r.status_code})")
        return parse_chart(payload, tf, time.time())

    async def history(self, symbol, tf, limit):
        async with self._client() as client:
            closed, forming = await self._fetch(client, symbol, tf, TF_MAP[tf][1])
        return closed[-limit:], forming

    async def stream(self, symbol, tf, seed=None):
        emitted = 0
        async with self._client() as client:
            yield None, False
            while True:
                closed, forming = await self._fetch(client, symbol, tf, TF_MAP[tf][2])
                for c in closed:
                    if c["time"] > emitted:
                        emitted = c["time"]
                        yield c, True
                if forming:
                    yield forming, False
                # market closed (nothing forming) -> poll gently
                await asyncio.sleep(self.poll if forming else max(self.poll, 30.0))
