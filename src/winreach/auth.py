"""Bearer-key check in front of every HTTP request."""

from __future__ import annotations

import hmac
import json


class RequireKey:
    """ASGI middleware: reject any HTTP request without 'Authorization: Bearer <key>'."""

    def __init__(self, app, key: str):
        if not key:
            raise ValueError("A key is required.")
        self.app = app
        self._expected = f"Bearer {key}".encode()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        given = b""
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                given = value
                break
        if hmac.compare_digest(given, self._expected):
            return await self.app(scope, receive, send)
        body = json.dumps({"error": "missing or wrong key"}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 401,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"www-authenticate", b"Bearer"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
