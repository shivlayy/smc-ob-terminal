from __future__ import annotations

from typing import AsyncIterator, Optional


class ProviderError(Exception):
    def __init__(self, message: str, code: str = "provider_error"):
        super().__init__(message)
        self.code = code


class Provider:
    id = "base"
    label = "Base"
    timezone: Optional[str] = None      # None -> browser local time
    timeframes: list[str] = []
    symbols: list[str] = []
    note = ""

    def describe(self) -> dict:
        return {"id": self.id, "label": self.label, "timezone": self.timezone,
                "timeframes": self.timeframes, "symbols": self.symbols,
                "note": self.note, **self.status()}

    def status(self) -> dict:
        return {"available": True, "configured": True, "reason": ""}

    def validate_symbol(self, symbol: str) -> str:
        symbol = (symbol or "").strip().upper()
        if not symbol:
            raise ProviderError("Symbol is required", "bad_request")
        return symbol

    async def history(self, symbol: str, tf: str, limit: int) -> tuple[list[dict], Optional[dict]]:
        """Return (closed candles ascending, forming candle or None)."""
        raise NotImplementedError

    def stream(self, symbol: str, tf: str, seed: Optional[dict]) -> AsyncIterator[tuple[Optional[dict], bool]]:
        """Async generator of (candle, is_closed). (None, False) = 'connected' heartbeat."""
        raise NotImplementedError
