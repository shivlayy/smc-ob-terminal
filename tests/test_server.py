import asyncio
from fastapi.testclient import TestClient

from server.main import create_app
from server.providers.base import Provider
from tests.helpers import T0, bar, bull_scenario


class FakeProvider(Provider):
    """Test-only stand-in for a market-data feed (the shipped app has no fake data)."""
    id, label, timeframes, symbols = "fake", "Fake", ["1m"], ["TEST"]

    def __init__(self):
        bars, self.trig, self.ob = bull_scenario(0, 100.0)
        self.hist = bars[:-1]            # history ends one candle BEFORE the trigger
        self.trigger_bar = bars[-1]
        self.next_bar = bar(self.trig + 1, 101.0)

    async def history(self, symbol, tf, limit):
        return self.hist[:], None

    async def stream(self, symbol, tf, seed=None):
        yield None, False
        await asyncio.sleep(0.2)
        t = self.trigger_bar
        yield {**t, "close": t["open"]}, False        # forming update (must NOT feed the engine)
        await asyncio.sleep(0.1)
        yield t, True                                  # closes -> engine runs -> zone appears
        await asyncio.sleep(0.1)
        yield self.next_bar, False
        await asyncio.sleep(30)


def recv_until(ws, kind, limit=20):
    for _ in range(limit):
        m = ws.receive_json()
        if m["type"] == kind:
            return m
    raise AssertionError(f"no {kind} message")


def test_live_flow_snapshot_forming_then_zone_on_close():
    fp = FakeProvider()
    app = create_app({"fake": fp})
    with TestClient(app) as client:
        cfg = client.get("/api/config").json()
        assert cfg["providers"][0]["id"] == "fake" and cfg["engine_defaults"]["threshold"] == 0.3
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"action": "subscribe", "provider": "fake", "symbol": "test", "timeframe": "1m"})
            snap = recv_until(ws, "snapshot")
            assert snap["zones"] == []                       # nothing detected yet in history
            assert snap["meta"]["symbol"] == "TEST" and len(snap["candles"]) == len(fp.hist)
            m = recv_until(ws, "candle")
            assert m["closed"] is False                      # forming update, no zones message yet
            closed = recv_until(ws, "candle")
            assert closed["closed"] is True
            z = recv_until(ws, "zones")
            assert len(z["zones"]) == 1 and z["zones"][0]["side"] == "bull"
            assert z["zones"][0]["detected_time"] == fp.trigger_bar["time"]


def test_bad_requests_return_errors_not_crashes():
    app = create_app({"fake": FakeProvider()})
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"action": "subscribe", "provider": "nope", "symbol": "X", "timeframe": "1m"})
        assert recv_until(ws, "error")["code"] == "bad_request"
        ws.send_json({"action": "subscribe", "provider": "fake", "symbol": "TEST", "timeframe": "9m"})
        assert recv_until(ws, "error")["code"] == "bad_request"
        ws.send_json({"action": "subscribe", "provider": "fake", "symbol": "TEST", "timeframe": "1m",
                      "engine": {"threshold": 99}})
        assert "between" in recv_until(ws, "error")["message"]
        ws.send_json({"action": "subscribe", "provider": "fake", "symbol": "TEST", "timeframe": "1m"})
        assert recv_until(ws, "snapshot")                    # socket still healthy


def test_password_protection(monkeypatch):
    import base64
    monkeypatch.setenv("APP_PASSWORD", "s3cret"); monkeypatch.setenv("APP_USER", "me")
    app = create_app({"fake": FakeProvider()})
    good = {"Authorization": "Basic " + base64.b64encode(b"me:s3cret").decode()}
    bad = {"Authorization": "Basic " + base64.b64encode(b"me:wrong").decode()}
    with TestClient(app) as c:
        assert c.get("/api/config").status_code == 401
        assert c.get("/api/config", headers=bad).status_code == 401
        assert c.get("/api/config", headers=good).status_code == 200
        assert c.get("/", headers=good).status_code == 200
        with c.websocket_connect("/ws", headers=good) as ws:
            ws.send_json({"action": "subscribe", "provider": "fake", "symbol": "TEST", "timeframe": "1m"})
            assert ws.receive_json()["type"] == "snapshot"
        try:
            with c.websocket_connect("/ws") as ws:
                ws.receive_json()
            assert False, "unauthenticated websocket was accepted"
        except Exception:
            pass
