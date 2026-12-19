"""
NSE (NIFTY 50) via DhanHQ.

Re-uses helpers from the user's own scanner_service.py (imported, never edited):
NIFTY50 list, _records_from_master / _get_any (instrument-master parsing) and
_normalize_candles (historical response parsing). Live data follows the same
pattern as the original: one MarketFeed (v2, Ticker packets) for the NIFTY 50
instruments, candles built from LTP using wall-clock time (the ticker packet's
LTT is only an HH:MM:SS string, exactly as in the original service).

Timeframes are built by aggregating 1-minute candles, anchored at the NSE open
(09:15 IST) like TradingView's NSE charts. The original README says the scanner
is 1m-only; aggregation is a data-layer addition and the engine is unchanged.
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
import datetime as dt
from pathlib import Path
from typing import Optional
from zoneinfo import ZoneInfo

import pandas as pd

from scanner_service import NIFTY50, _get_any, _normalize_candles, _records_from_master  # user's file

from ..candles import TF_SECONDS, normalise_series
from .base import Provider, ProviderError

IST = ZoneInfo("Asia/Kolkata")
IST_OFFSET = 19800
OPEN_S, CLOSE_S = 9 * 3600 + 15 * 60, 15 * 3600 + 30 * 60   # 09:15 / 15:30 IST
DATA_DIR = Path(__file__).resolve().parents[2] / "data"


# ------------------------------------------------------------ session maths
def session_bounds(epoch: float) -> tuple[int, int]:
    local = int(epoch) + IST_OFFSET
    day0 = local - local % 86400
    return day0 + OPEN_S - IST_OFFSET, day0 + CLOSE_S - IST_OFFSET


def bucket_start(epoch: float, tfsec: int) -> Optional[int]:
    o, c = session_bounds(epoch)
    if epoch < o or epoch >= c:
        return None
    return o + (int(epoch) - o) // tfsec * tfsec


def bucket_end(start: int, tfsec: int) -> int:
    return min(start + tfsec, session_bounds(start)[1])


def aggregate(minute_bars: list[dict], tfsec: int) -> list[dict]:
    out: dict[int, dict] = {}
    for b in minute_bars:
        s = bucket_start(b["time"], tfsec)
        if s is None:
            continue
        c = out.get(s)
        if c is None:
            out[s] = {"time": s, "open": b["open"], "high": b["high"], "low": b["low"],
                      "close": b["close"], "volume": b["volume"]}
        else:
            c["high"], c["low"] = max(c["high"], b["high"]), min(c["low"], b["low"])
            c["close"], c["volume"] = b["close"], c["volume"] + b["volume"]
    return [out[k] for k in sorted(out)]


def _in_session_fraction(times: list[int]) -> float:
    return sum(bucket_start(t, 60) is not None for t in times) / max(1, len(times))


# ------------------------------------------------------------------ service
class DhanService:
    def __init__(self):
        self.client_id = os.getenv("DHAN_CLIENT_ID", "").strip()
        self.token = os.getenv("DHAN_ACCESS_TOKEN", "").strip()
        for ph in ("your_dhan_client_id", "your_dhan_access_token"):
            self.client_id = "" if self.client_id == ph else self.client_id
            self.token = "" if self.token == ph else self.token
        self.ctx = self.dhan = None
        self.sid: dict[str, str] = {}
        self.by_sid: dict[str, str] = {}
        self.queues: dict[str, set] = {}
        self.error: Optional[str] = None
        self.live = False
        self._gen = 0
        self._feed = None
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.token)

    def configure(self, client_id: str, token: str):
        self.shutdown()
        self.client_id, self.token = client_id.strip(), token.strip()
        self.ctx = self.dhan = None
        self.sid, self.by_sid, self.error = {}, {}, None

    def shutdown(self):
        self._gen += 1
        self.live = False
        try:
            if self._feed:
                self._feed.close_connection()
        except Exception:
            pass
        self._feed = None

    # -- startup (blocking parts run in a worker thread)
    def _init_blocking(self):
        try:
            from dhanhq import DhanContext, dhanhq
        except ImportError as e:
            raise ProviderError("The 'dhanhq' package is not installed (pip install dhanhq)") from e
        self.ctx = DhanContext(self.client_id, self.token)
        self.dhan = dhanhq(self.ctx)
        DATA_DIR.mkdir(exist_ok=True)
        try:
            raw = self.dhan.fetch_security_list("compact", filename=str(DATA_DIR / "security_id_list.csv"))
        except Exception as e:
            raise ProviderError(f"Could not download Dhan's instrument master: {e}") from e
        wanted = {s.upper() for s in NIFTY50}
        found: dict[str, str] = {}
        for row in _records_from_master(raw):          # same matching rules as resolve_nifty50()
            if not isinstance(row, dict):
                continue
            sym = _get_any(row, ["SEM_TRADING_SYMBOL", "tradingSymbol", "symbol", "SEM_CUSTOM_SYMBOL"])
            seg = _get_any(row, ["SEM_EXM_EXCH_ID", "exchangeSegment", "exchange_segment"])
            sid = _get_any(row, ["SEM_SMST_SECURITY_ID", "securityId", "security_id"])
            ins = _get_any(row, ["SEM_INSTRUMENT_NAME", "instrument", "instrumentType"])
            if sym is None or sid is None:
                continue
            sym = str(sym).upper().strip().replace("-EQ", "")
            if sym in wanted and (seg is None or "NSE" in str(seg).upper()) and (
                    ins is None or str(ins).upper() in ("EQUITY", "EQ", "STOCK")):
                found[sym] = str(sid)
        if not found:
            raise ProviderError("None of the NIFTY 50 symbols were found in Dhan's instrument master "
                                "(check the master's column names / your credentials).")
        self.sid = found
        self.by_sid = {v: k for k, v in found.items()}

    async def ensure_ready(self, loop: asyncio.AbstractEventLoop):
        if not self.configured:
            raise ProviderError("Connect your Dhan Client ID and Access Token first.", "dhan_credentials")
        async with self._lock:
            self._loop = loop
            if self.dhan is None:
                await asyncio.to_thread(self._init_blocking)
            if not (self._thread and self._thread.is_alive()):
                self._gen += 1
                self.error, self.live = None, False
                self._thread = threading.Thread(target=self._feed_loop, args=(self._gen,), daemon=True)
                self._thread.start()

    # -- live feed thread (same pattern as the original ScannerService._run)
    def _feed_loop(self, gen: int):
        try:
            from dhanhq import MarketFeed
            instruments = [(MarketFeed.NSE, sid, MarketFeed.Ticker) for sid in self.sid.values()]
            self._feed = MarketFeed(self.ctx, instruments, "v2")
            self._feed.run_forever()
            self.live = True
            while gen == self._gen:
                packet = self._feed.get_data()
                if packet:
                    self._on_packet(packet)
                else:
                    time.sleep(0.05)
        except Exception as e:                         # surfaced to sessions, which retry
            if gen == self._gen:
                self.error = f"Dhan feed error: {e}"
        finally:
            if gen == self._gen:
                self.live = False

    def _on_packet(self, packet):
        for p in (packet if isinstance(packet, list) else [packet]):
            if not isinstance(p, dict):
                continue
            sid = str(p.get("security_id", p.get("securityId", p.get("securityID", ""))))
            symbol = self.by_sid.get(sid)
            if not symbol or symbol not in self.queues:
                continue
            price = p.get("LTP", p.get("ltp", p.get("last_price", p.get("price"))))
            try:
                price = float(price)
            except (TypeError, ValueError):
                continue
            if price > 0 and self._loop:
                self._loop.call_soon_threadsafe(self._dispatch, symbol, price, time.time())

    def _dispatch(self, symbol, price, ts):
        for q in list(self.queues.get(symbol, ())):
            q.put_nowait((price, ts))

    def subscribe(self, symbol) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=5000)
        self.queues.setdefault(symbol, set()).add(q)
        return q

    def unsubscribe(self, symbol, q):
        self.queues.get(symbol, set()).discard(q)
        if not self.queues.get(symbol):
            self.queues.pop(symbol, None)

    # -- historical 1m candles
    def fetch_minutes(self, symbol) -> list[dict]:
        sid = self.sid.get(symbol)
        if not sid:
            raise ProviderError(f"{symbol} is not in the NIFTY 50 list mapped from Dhan", "bad_request")
        end = dt.datetime.now(IST).date()
        start = end - dt.timedelta(days=7)                      # same window as the original seed
        resp = self.dhan.intraday_minute_data(security_id=sid, exchange_segment="NSE_EQ",
                                              instrument_type="EQUITY", from_date=start.isoformat(),
                                              to_date=end.isoformat(), interval=1)
        if isinstance(resp, dict) and str(resp.get("status", "success")).lower() == "failure":
            raise ProviderError(f"Dhan history error: {resp.get('remarks') or resp.get('data')}")
        frame = _normalize_candles(resp)                          # user's parser
        if frame.empty or not isinstance(frame.index, pd.DatetimeIndex):
            raise ProviderError("Dhan returned no 1-minute candles for this symbol.")
        frame = frame[~frame.index.isna()].sort_index()
        secs = (pd.DatetimeIndex(frame.index).as_unit("ns").asi8 // 10**9).tolist()
        # Safety net: some Dhan endpoints label IST wall-clock seconds as epoch. Pick the
        # offset that puts the candles inside NSE hours.
        shift = max((0, -IST_OFFSET), key=lambda s: _in_session_fraction([t + s for t in secs]))
        rows = [{"time": t + shift, "open": o, "high": h, "low": l, "close": c, "volume": v or 0}
                for t, o, h, l, c, v in zip(secs, frame["open"], frame["high"], frame["low"],
                                            frame["close"], frame.get("volume", [0] * len(secs)))]
        return normalise_series(rows)


# ----------------------------------------------------------------- provider
class DhanProvider(Provider):
    id = "dhan"
    label = "NSE · NIFTY 50 (DhanHQ)"
    timezone = "Asia/Kolkata"
    timeframes = ["1m", "5m", "15m", "30m", "1h"]
    symbols = list(NIFTY50)
    note = "NSE trades Mon-Fri 09:15-15:30 IST. Outside those hours you see the latest sessions, no live ticks."

    def __init__(self):
        self.svc = DhanService()

    def status(self):
        try:
            import dhanhq  # noqa: F401
            ok, why = True, ""
        except ImportError:
            ok, why = False, "dhanhq package not installed"
        return {"available": ok, "configured": self.svc.configured, "reason": why}

    def validate_symbol(self, symbol):
        symbol = (symbol or "").strip().upper()
        if symbol not in NIFTY50:
            raise ProviderError(f"{symbol or '(empty)'} is not in the NIFTY 50 list", "bad_request")
        return symbol

    async def history(self, symbol, tf, limit):
        await self.svc.ensure_ready(asyncio.get_running_loop())
        minutes = await asyncio.to_thread(self.svc.fetch_minutes, symbol)
        tfsec = TF_SECONDS[tf]
        now = time.time()
        closed, forming = [], None
        for c in aggregate(minutes, tfsec):
            if now >= bucket_end(c["time"], tfsec):
                closed.append(c)
            else:
                forming = c
        return closed[-limit:], forming

    async def stream(self, symbol, tf, seed=None):
        await self.svc.ensure_ready(asyncio.get_running_loop())
        tfsec = TF_SECONDS[tf]
        q = self.svc.subscribe(symbol)
        forming = dict(seed) if seed else None
        announced = False
        try:
            while True:
                if self.svc.error:
                    raise ProviderError(self.svc.error)
                if self.svc.live and not announced:
                    announced = True
                    yield None, False
                try:
                    price, ts = await asyncio.wait_for(q.get(), timeout=1.0)
                except asyncio.TimeoutError:
                    price = ts = None
                if forming and time.time() >= bucket_end(forming["time"], tfsec):
                    yield forming, True                    # bucket finished (incl. 15:30 close)
                    forming = None
                if price is None:
                    continue
                s = bucket_start(ts, tfsec)
                if s is None or (forming and s < forming["time"]):
                    continue                              # outside NSE hours / late tick
                if forming and forming["time"] == s:
                    forming["high"] = max(forming["high"], price)
                    forming["low"] = min(forming["low"], price)
                    forming["close"] = price
                else:
                    forming = {"time": s, "open": price, "high": price, "low": price,
                               "close": price, "volume": 0.0}
                yield dict(forming), False
        finally:
            self.svc.unsubscribe(symbol, q)
