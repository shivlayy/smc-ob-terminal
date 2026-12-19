"""Optional HTTP Basic password for the whole site (pages, API and WebSocket).
Enabled only when APP_PASSWORD is set; otherwise the site stays open (fine for localhost)."""
import base64
import secrets


class BasicAuthMiddleware:
    def __init__(self, app, user: str, password: str):
        self.app, self.user, self.password = app, user.encode(), password.encode()

    def _ok(self, scope) -> bool:
        for k, v in scope.get("headers", []):
            if k == b"authorization" and v[:6].lower() == b"basic ":
                try:
                    u, _, p = base64.b64decode(v[6:]).partition(b":")
                except Exception:
                    return False
                return secrets.compare_digest(u, self.user) & secrets.compare_digest(p, self.password)
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket") or self._ok(scope):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"www-authenticate", b'Basic realm="SMC OB Terminal"'), (b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": b"Login required"})
