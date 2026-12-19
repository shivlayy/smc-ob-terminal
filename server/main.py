from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .hub import ENGINE_LIMITS, Client, Hub
from .providers.base import ProviderError

log = logging.getLogger("smc.main")
WEB_DIR = Path(__file__).resolve().parents[1] / "web"


class DhanCredentials(BaseModel):
    client_id: str
    access_token: str


def default_providers() -> dict:
    from .providers.binance import BinanceProvider
    from .providers.dhan import DhanProvider
    from .providers.yahoo import YahooProvider
    return {p.id: p for p in (BinanceProvider(), YahooProvider(), DhanProvider())}


def create_app(providers: dict | None = None) -> FastAPI:
    hub = Hub(providers if providers is not None else default_providers())

    @asynccontextmanager
    async def lifespan(app):
        yield
        await hub.shutdown()
        dhan = hub.providers.get("dhan")
        if dhan is not None and hasattr(dhan, "svc"):
            dhan.svc.shutdown()

    app = FastAPI(title="SMC Order Block Terminal", lifespan=lifespan)

    @app.get("/api/config")
    async def config():
        return {"providers": [p.describe() for p in hub.providers.values()],
                "engine_defaults": {k: v[2] for k, v in ENGINE_LIMITS.items()},
                "engine_limits": {k: [v[0], v[1]] for k, v in ENGINE_LIMITS.items()}}

    @app.post("/api/dhan/credentials")
    async def dhan_credentials(body: DhanCredentials):
        dhan = hub.providers.get("dhan")
        if dhan is None:
            raise HTTPException(404, "Dhan provider is not enabled")
        if not body.client_id.strip() or not body.access_token.strip():
            raise HTTPException(400, "Client ID and Access Token are required")
        dhan.svc.configure(body.client_id, body.access_token)   # kept in memory only
        try:
            await dhan.svc.ensure_ready(asyncio.get_running_loop())
        except ProviderError as e:
            dhan.svc.configure("", "")
            raise HTTPException(400, str(e))
        except Exception as e:
            dhan.svc.configure("", "")
            raise HTTPException(400, f"Dhan rejected the credentials: {e}")
        return {"ok": True, "symbols": len(dhan.svc.sid)}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        client = Client(ws)
        try:
            while True:
                try:
                    msg = json.loads(await ws.receive_text())
                except ValueError:
                    await client.send({"type": "error", "code": "bad_request", "message": "Invalid JSON"})
                    continue
                if not isinstance(msg, dict) or msg.get("action") != "subscribe":
                    continue
                try:
                    await hub.subscribe(client, msg)
                except ProviderError as e:
                    await client.send({"type": "error", "code": e.code, "message": str(e)})
                except ValueError as e:
                    await client.send({"type": "error", "code": "bad_request", "message": str(e)})
                except Exception as e:                      # never kill the socket on a bad request
                    log.exception("subscribe failed")
                    await client.send({"type": "error", "code": "server_error", "message": f"Unexpected error: {e}"})
        except WebSocketDisconnect:
            pass
        finally:
            client.alive = False
            hub.release(client)

    @app.get("/")
    async def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/", StaticFiles(directory=WEB_DIR), name="web")
    app.state.hub = hub
    if os.getenv("APP_PASSWORD"):                       # password-protect when deployed
        from .auth import BasicAuthMiddleware
        app.add_middleware(BasicAuthMiddleware, user=os.getenv("APP_USER", "admin"),
                           password=os.environ["APP_PASSWORD"])
    return app


app = create_app()
