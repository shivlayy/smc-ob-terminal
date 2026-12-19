"""Binance public market data (REST klines + kline WebSocket). No API key."""
from __future__ import annotations

import json
import os
import re
import time

import httpx
import websockets

from ..candles import clean_candle, normalise_series
from .base import Provider, ProviderError


class BinanceProvider(Provider):
    id = "binance"
    label = "Crypto · Binance (live, no API key)"
    timezone = None
    timeframes = ["1m", "5m", "15m", "30m", "1h", "4h", "1d"]
    symbols = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT",
               "ADAUSDT", "AVAXUSDT", "LINKUSDT", "TONUSDT"]
    note = "Crypto trades 24/7, so candles update live at any time."

    def __init__(self):
        self.rest = os.getenv("BINANCE_REST", "https://api.binance.com").rstrip("/")
        self.ws = os.getenv("BINANCE_WS", "wss://stream.binance.com:9443").rstrip("/")

    def validate_symbol(self, symbol):
        symbol = (symbol or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{5,20}", symbol):
            raise ProviderError("Enter a Binance pair such as BTCUSDT", "bad_request")
        return symbol

    async def history(self, symbol, tf, limit):
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.get(f"{self.rest}/api/v3/klines",
                                     params={"symbol": symbol, "interval": tf,
                                             "limit": min(int(limit), 1000)})
        except httpx.HTTPError as e:
            raise ProviderError(f"Cannot reach Binance: {e}") from e
        if r.status_code != 200:
            raise ProviderError(f"Binance rejected {symbol} {tf} ({r.status_code}): {r.text[:160]}")
        now_ms = int(time.time() * 1000)
        closed_rows, forming_row = [], None
        for k in r.json():
            row = {"time": k[0] // 1000, "open": k[1], "high": k[2], "low": k[3],
                   "close": k[4], "volume": k[5]}
            if int(k[6]) < now_ms:          # close time already passed -> closed candle
                closed_rows.append(row)
            else:
                forming_row = row
        closed = normalise_series(closed_rows)
        forming = clean_candle(forming_row) if forming_row else None
        return closed, forming

    async def stream(self, symbol, tf, seed=None):
        url = f"{self.ws}/ws/{symbol.lower()}@kline_{tf}"
        async with websockets.connect(url, ping_interval=20, ping_timeout=20, max_queue=256) as sock:
            yield None, False                      # connected heartbeat
            async for raw in sock:
                try:
                    k = json.loads(raw).get("k")
                except ValueError:
                    continue
                if not k:
                    continue
                c = clean_candle({"time": int(k["t"]) // 1000, "open": k["o"], "high": k["h"],
                                  "low": k["l"], "close": k["c"], "volume": k["v"]})
                if c:
                    yield c, bool(k.get("x"))
