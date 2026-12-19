"""Sessions: one per (provider, symbol, timeframe, engine params), shared by all browsers."""
from __future__ import annotations

import asyncio
import json
import logging

from .ob_tracker import OBTracker
from .providers.base import ProviderError

log = logging.getLogger("smc.hub")
HISTORY_LIMIT = 1000
MAX_CANDLES = 5000
IDLE_GRACE_S = 30

ENGINE_LIMITS = {            # same ranges as the original Streamlit controls
    "left": (4, 100, 20), "right": (4, 50, 5),
    "max_zones": (4, 50, 10), "threshold": (0.05, 2.0, 0.30),
}


def parse_engine(d: dict) -> dict:
    out = {}
    for key, (lo, hi, default) in ENGINE_LIMITS.items():
        try:
            v = float(d.get(key, default))
        except (TypeError, ValueError):
            raise ValueError(f"Invalid engine parameter: {key}")
        if not lo <= v <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        out[key] = v if key == "threshold" else int(v)
    return {"left_bars": out["left"], "right_bars": out["right"],
            "max_zones": out["max_zones"], "ob_threshold": out["threshold"]}


class Client:
    def __init__(self, ws):
        self.ws, self.session, self.gen, self.alive = ws, None, 0, True

    async def send_raw(self, text: str) -> bool:
        try:
            await self.ws.send_text(text)
            return True
        except Exception:
            self.alive = False
            return False

    async def send(self, obj) -> bool:
        return await self.send_raw(json.dumps(obj, separators=(",", ":")))


class Session:
    def __init__(self, hub, key, provider, symbol, tf, params):
        self.hub, self.key, self.provider = hub, key, provider
        self.symbol, self.tf, self.params = symbol, tf, params
        self.clients: set[Client] = set()
        self.closed: list[dict] = []
        self.forming = None
        self.tracker = OBTracker(**params)
        self.state, self.message = "connecting", ""
        self.task = None
        self.idle_handle = None

    # ---------------------------------------------------------------- load
    async def start(self):
        closed, forming = await self.provider.history(self.symbol, self.tf, HISTORY_LIMIT)
        self._load(closed, forming)
        self.task = asyncio.create_task(self._pump(), name=f"pump:{self.key}")

    def _load(self, closed, forming):
        self.tracker = OBTracker(**self.params)
        for c in closed:                        # closed candles only -> no repainting
            self.tracker.feed(c)
        self.closed, self.forming = closed[-MAX_CANDLES:], forming

    # ------------------------------------------------------------- payloads
    def meta(self):
        e = self.params
        return {"provider": self.provider.id, "symbol": self.symbol, "timeframe": self.tf,
                "timezone": self.provider.timezone, "candles_analysed": self.tracker.candles_analysed,
                "engine": {"left": e["left_bars"], "right": e["right_bars"],
                           "max_zones": e["max_zones"], "threshold": e["ob_threshold"]}}

    def snapshot(self):
        candles = self.closed + ([self.forming] if self.forming else [])
        return {"type": "snapshot", "meta": self.meta(), "state": self.state,
                "message": self.message, "candles": candles, "zones": self.tracker.zones()}

    async def broadcast(self, obj):
        text = json.dumps(obj, separators=(",", ":"))
        for c in list(self.clients):
            if not await c.send_raw(text):
                self.clients.discard(c)

    async def _set_state(self, state, message=""):
        if (state, message) != (self.state, self.message):
            self.state, self.message = state, message
            await self.broadcast({"type": "status", "state": state, "message": message})

    # ------------------------------------------------------------- live loop
    async def _pump(self):
        backoff = 1
        while True:
            try:
                async for candle, is_closed in self.provider.stream(self.symbol, self.tf, self.forming):
                    backoff = 1
                    if candle is None:
                        await self._set_state("live")
                        continue
                    await self._set_state("live")
                    await self._on_candle(candle, is_closed)
                await self._set_state("reconnecting", "Feed closed by server")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("stream %s failed: %s", self.key, e)
                await self._set_state("reconnecting", str(e))
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)
            try:
                await self._resync()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                await self._set_state("reconnecting", str(e))

    async def _on_candle(self, c, is_closed):
        last_closed = self.closed[-1]["time"] if self.closed else 0
        if c["time"] <= last_closed:
            return                                   # duplicate / stale update
        if is_closed:
            self.closed.append(c)
            del self.closed[:-MAX_CANDLES]
            self.forming = None
            self.tracker.feed(c)                    # engine sees the candle once, when it closes
            await self.broadcast({"type": "candle", "closed": True, "candle": c})
            await self.broadcast({"type": "zones", "zones": self.tracker.zones(),
                                  "candles_analysed": self.tracker.candles_analysed})
        else:
            self.forming = c
            await self.broadcast({"type": "candle", "closed": False, "candle": c})

    async def _resync(self):
        """After a reconnect, fill any candles missed while offline, then tell clients."""
        closed, forming = await self.provider.history(self.symbol, self.tf, HISTORY_LIMIT)
        last = self.closed[-1]["time"] if self.closed else 0
        missed = [c for c in closed if c["time"] > last]
        if missed or (forming and (not self.forming or forming["time"] != self.forming["time"])):
            for c in missed:
                self.closed.append(c)
                self.tracker.feed(c)
            self.forming = forming
            await self.broadcast(self.snapshot())

    # ------------------------------------------------------------- clients
    def add_client(self, client):
        if self.idle_handle:
            self.idle_handle.cancel()
            self.idle_handle = None
        self.clients.add(client)

    def remove_client(self, client):
        self.clients.discard(client)
        if not self.clients and not self.idle_handle:
            loop = asyncio.get_running_loop()
            self.idle_handle = loop.call_later(IDLE_GRACE_S, lambda: asyncio.create_task(self.hub.close_if_idle(self)))

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except (asyncio.CancelledError, Exception):
                pass


class Hub:
    def __init__(self, providers: dict):
        self.providers = providers
        self.sessions: dict = {}
        self.locks: dict = {}

    async def subscribe(self, client: Client, req: dict):
        provider = self.providers.get(str(req.get("provider", "")))
        if provider is None:
            raise ValueError("Unknown data provider")
        tf = str(req.get("timeframe", ""))
        if tf not in provider.timeframes:
            raise ValueError(f"Timeframe {tf} is not available for {provider.label}")
        symbol = provider.validate_symbol(str(req.get("symbol", "")))
        params = parse_engine(req.get("engine") or {})

        client.gen += 1
        gen = client.gen
        self.release(client)
        key = (provider.id, symbol, tf, tuple(sorted(params.items())))
        async with self.locks.setdefault(key, asyncio.Lock()):
            session = self.sessions.get(key)
            if session is None:
                session = Session(self, key, provider, symbol, tf, params)
                await session.start()
                self.sessions[key] = session
        if client.gen != gen or not client.alive:     # superseded while loading
            if not session.clients:
                session.remove_client(client)
            return
        session.add_client(client)
        client.session = session
        await client.send(session.snapshot())

    def release(self, client: Client):
        if client.session:
            client.session.remove_client(client)
            client.session = None

    async def close_if_idle(self, session: Session):
        if session.clients:
            return
        self.sessions.pop(session.key, None)
        await session.stop()

    async def shutdown(self):
        for s in list(self.sessions.values()):
            await s.stop()
        self.sessions.clear()
