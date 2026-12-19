import threading, time, datetime as dt, traceback
from collections import defaultdict
import pandas as pd
from engine import TMFEngine

NIFTY50 = [
    "ADANIENT","ADANIPORTS","APOLLOHOSP","ASIANPAINT","AXISBANK",
    "BAJAJ-AUTO","BAJFINANCE","BAJAJFINSV","BEL","BHARTIARTL",
    "CIPLA","COALINDIA","DRREDDY","EICHERMOT","ETERNAL",
    "GRASIM","HCLTECH","HDFCBANK","HDFCLIFE","HEROMOTOCO",
    "HINDALCO","HINDUNILVR","ICICIBANK","INDIGO","INFY",
    "ITC","JIOFIN","JSWSTEEL","KOTAKBANK","LT",
    "M&M","MARUTI","NESTLEIND","NTPC","ONGC",
    "POWERGRID","RELIANCE","SBILIFE","SBIN","SHRIRAMFIN",
    "SUNPHARMA","TATACONSUM","TATASTEEL","TCS","TECHM",
    "TITAN","TRENT","ULTRACEMCO","WIPRO"
]

def _records_from_master(raw):
    if isinstance(raw, pd.DataFrame):
        return raw.to_dict("records")
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("data", "DATA", "securityList", "securities"):
            if isinstance(raw.get(key), list):
                return raw[key]
        return [raw]
    if isinstance(raw, str):
        import io
        try:
            return pd.read_csv(io.StringIO(raw)).to_dict("records")
        except Exception:
            return []
    return []

def _get_any(row, names):
    lower = {str(k).lower(): v for k, v in row.items()}
    for n in names:
        if n.lower() in lower:
            return lower[n.lower()]
    return None

def resolve_nifty50(dhan):
    """Resolve current Dhan security IDs against the NIFTY 50 symbol allowlist."""
    raw = dhan.fetch_security_list("compact")
    records = _records_from_master(raw)
    wanted = {s.upper() for s in NIFTY50}
    out = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        symbol = _get_any(row, ["SEM_TRADING_SYMBOL", "tradingSymbol", "symbol", "SEM_CUSTOM_SYMBOL"])
        seg = _get_any(row, ["SEM_EXM_EXCH_ID", "exchangeSegment", "exchange_segment"])
        sid = _get_any(row, ["SEM_SMST_SECURITY_ID", "securityId", "security_id"])
        instrument = _get_any(row, ["SEM_INSTRUMENT_NAME", "instrument", "instrumentType"])
        if symbol is None or sid is None:
            continue
        symbol = str(symbol).upper().strip()
        symbol = symbol.replace("-EQ", "")
        if symbol in wanted and (seg is None or "NSE" in str(seg).upper()) and (
            instrument is None or str(instrument).upper() in ("EQUITY", "EQ", "STOCK")
        ):
            out[symbol] = str(sid)
    missing = wanted - set(out)
    if missing:
        raise RuntimeError("Could not map these NIFTY 50 symbols from Dhan's instrument master: " +
                           ", ".join(sorted(missing)) +
                           ". Check the current Dhan instrument master format / symbol naming.")
    return out

def _normalize_candles(resp):
    data = resp.get("data", resp) if isinstance(resp, dict) else resp
    if isinstance(data, dict) and all(k in data for k in ("open","high","low","close")):
        n = min(len(data[k]) for k in ("open","high","low","close"))
        frame = pd.DataFrame({
            "open": data["open"][:n], "high": data["high"][:n],
            "low": data["low"][:n], "close": data["close"][:n],
            "volume": data.get("volume", [0]*n)[:n]
        })
        ts = data.get("timestamp") or data.get("start_Time") or data.get("time")
        if ts is not None:
            frame.index = pd.to_datetime(ts[:n], unit="s", errors="coerce")
        return frame.dropna(subset=["open","high","low","close"])
    if isinstance(data, list):
        frame = pd.DataFrame(data)
        cols = {c.lower(): c for c in frame.columns}
        rename = {}
        for target in ("open","high","low","close","volume"):
            if target in cols: rename[cols[target]] = target
        frame = frame.rename(columns=rename)
        if "timestamp" in cols:
            frame.index = pd.to_datetime(frame[cols["timestamp"]], errors="coerce")
        return frame
    return pd.DataFrame(columns=["open","high","low","close","volume"])

class ScannerService:
    def __init__(self, client_id, access_token, timeframe="1m", left_bars=20,
                 right_bars=5, max_zones=10, ob_threshold=0.30):
        from dhanhq import DhanContext, dhanhq
        self.ctx = DhanContext(client_id, access_token)
        self.dhan = dhanhq(self.ctx)
        self.timeframe = timeframe
        self.left_bars, self.right_bars = left_bars, right_bars
        self.max_zones, self.ob_threshold = max_zones, ob_threshold
        self.symbols = {}
        self.frames = {}
        self.engines = {}
        self.latest = {}
        self.feed = None
        self.running = False
        self.thread = None
        self.lock = threading.RLock()
        self.last_update = None
        self.last_rebuild = {}
        self.message = "Resolving NIFTY 50 instruments…"
        self.feed_state = "Starting"

    def set_parameters(self, timeframe, left_bars, right_bars, max_zones, ob_threshold):
        # Timeframe is intentionally fixed to 1-minute candles.
        timeframe = "1m"
        with self.lock:
            changed = (left_bars != self.left_bars or right_bars != self.right_bars or
                       max_zones != self.max_zones or ob_threshold != self.ob_threshold)
            self.timeframe, self.left_bars, self.right_bars = "1m", left_bars, right_bars
            self.max_zones, self.ob_threshold = max_zones, ob_threshold
            if changed:
                self.engines = {s: TMFEngine(left_bars, right_bars, max_zones, ob_threshold)
                                for s in self.symbols}
                for s, frame in self.frames.items():
                    self._rebuild_engine(s, frame)

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        try:
            if self.feed: self.feed.close_connection()
        except Exception:
            pass

    def _run(self):
        try:
            self.symbols = resolve_nifty50(self.dhan)
            self.message = f"Mapped {len(self.symbols)} NIFTY 50 instruments. Loading candles…"
            self.engines = {s: TMFEngine(self.left_bars, self.right_bars, self.max_zones, self.ob_threshold)
                            for s in self.symbols}
            self._seed_history()
            from dhanhq import MarketFeed
            instruments = [(MarketFeed.NSE, sid, MarketFeed.Ticker) for sid in self.symbols.values()]
            self.feed = MarketFeed(self.ctx, instruments, "v2")
            self.feed_state = "Connecting"
            self.feed.run_forever()
            self.feed_state = "Connected"
            while self.running:
                packet = self.feed.get_data()
                if packet:
                    self._handle_packet(packet)
                else:
                    time.sleep(0.05)
        except Exception as e:
            self.feed_state = "Error"
            self.message = f"{e}"
            traceback.print_exc()

    def _seed_history(self):
        end = dt.date.today()
        start = end - dt.timedelta(days=7)
        for symbol, sid in self.symbols.items():
            if not self.running: return
            try:
                response = self.dhan.intraday_minute_data(
                    security_id=sid, exchange_segment="NSE_EQ", instrument_type="EQUITY",
                    from_date=start.isoformat(), to_date=end.isoformat(), interval=1
                )
                frame = _normalize_candles(response)
                if not frame.empty:
                    if not isinstance(frame.index, pd.DatetimeIndex):
                        ts = response.get("data", {}).get("timestamp", []) if isinstance(response, dict) else []
                        if ts: frame.index = pd.to_datetime(ts, unit="s")
                    frame = frame[~frame.index.isna()].sort_index()
                    self.frames[symbol] = frame
                    self._rebuild_engine(symbol, frame)
            except Exception as e:
                self.message = f"Historical seed warning for {symbol}: {e}"

    def _rebuild_engine(self, symbol, frame):
        # Keep source candles at one-minute resolution; no higher-timeframe aggregation.
        if isinstance(frame.index, pd.DatetimeIndex):
            agg = frame.resample("1min", label="left", closed="left").agg(
                {"open":"first","high":"max","low":"min","close":"last","volume":"sum"}).dropna()
        else:
            agg = frame.copy()
        engine = TMFEngine(self.left_bars, self.right_bars, self.max_zones, self.ob_threshold)
        for ts, row in agg.iterrows():
            engine.update(dict(timestamp=ts, **row.to_dict()))
        self.engines[symbol] = engine

    def _handle_packet(self, packet):
        packets = packet if isinstance(packet, list) else [packet]
        for p in packets:
            if not isinstance(p, dict): continue
            sid = str(p.get("security_id", p.get("securityId", p.get("securityID", ""))))
            symbol = next((s for s, v in self.symbols.items() if v == sid), None)
            if not symbol: continue
            price = p.get("LTP", p.get("ltp", p.get("last_price", p.get("price"))))
            if price is None: continue
            try: price = float(price)
            except (ValueError, TypeError): continue
            ts = p.get("LTT") or p.get("timestamp") or p.get("exchange_time")
            now = pd.Timestamp.now(tz="Asia/Kolkata")
            if ts:
                try:
                    ts_num = float(ts)
                    stamp = pd.to_datetime(ts_num, unit="s", utc=True).tz_convert("Asia/Kolkata") if ts_num > 1e9 else pd.Timestamp(ts)
                    now = stamp
                except Exception: pass
            minute = now.floor("min")
            with self.lock:
                frame = self.frames.get(symbol, pd.DataFrame(columns=["open","high","low","close","volume"]))
                if not isinstance(frame.index, pd.DatetimeIndex):
                    frame.index = pd.DatetimeIndex([])
                if minute in frame.index:
                    frame.loc[minute, "high"] = max(float(frame.loc[minute,"high"]), price)
                    frame.loc[minute, "low"] = min(float(frame.loc[minute,"low"]), price)
                    frame.loc[minute, "close"] = price
                else:
                    frame.loc[minute, ["open","high","low","close","volume"]] = [price,price,price,price,0]
                frame = frame.sort_index().tail(2500)
                self.frames[symbol] = frame
                self.latest[symbol] = price
                # Recalculate this symbol at most every 2 seconds; always recalculate on a new minute.
                last_rebuild = self.last_rebuild.get(symbol)
                if last_rebuild is None or minute != last_rebuild[0] or (now - last_rebuild[1]).total_seconds() >= 2:
                    self._rebuild_engine(symbol, frame)
                    self.last_rebuild[symbol] = (minute, now)
                self.last_update = now.strftime("%H:%M:%S")
        self.feed_state = "Connected"

    def snapshot(self):
        out = []
        with self.lock:
            for symbol, engine in self.engines.items():
                price = self.latest.get(symbol)
                if price is None and symbol in self.frames and len(self.frames[symbol]):
                    price = float(self.frames[symbol]["close"].iloc[-1])
                if price is None: continue
                info = engine.describe(price)
                out.append({"symbol": symbol, "ltp": round(price, 2), **info})
        return sorted(out, key=lambda x: (x.get("distance_pct", 999) if x.get("distance_pct") is not None else 999))

    def status(self):
        return {"feed": self.feed_state, "stocks": len(self.symbols),
                "last_update": self.last_update, "message": self.message}
