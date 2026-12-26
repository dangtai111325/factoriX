"""Observe external HTTP and socket traffic without retaining requests, headers or frame contents."""

from __future__ import annotations

from time import monotonic

from starlette.types import ASGIApp, Receive, Scope, Send

from factorix.application.integration_metrics import metrics

_PREFIX = "/api/integration/v1/"


def category(path: str) -> str:
    parts = path.removeprefix(_PREFIX).split("/")
    if parts[0] == "history" or "history" in parts:
        return "history"
    if parts[-1] == "latest":
        return "latest"
    if parts[0] in {"system", "edges", "connections", "sync"}:
        return "monitoring"
    if parts[0] in {"origins", "assets", "asset-types", "signals", "points", "search", "models", "dashboards"}:
        return "catalog"
    return "other"


class IntegrationMetrics:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if scope["type"] not in ("http", "websocket") or not path.startswith(_PREFIX):
            await self.app(scope, receive, send)
            return
        socket = scope["type"] == "websocket"
        start = monotonic()
        accepted = False
        success = False
        size = 0

        async def capture(message):
            nonlocal accepted, success, size
            kind = message["type"]
            if kind == "websocket.send":
                frame = message.get("bytes") or (message.get("text") or "").encode()
                sent = monotonic()
                delivered = False
                try:
                    await send(message)
                    delivered = True
                finally:
                    metrics.record(scope.get("state", {}).get("integration_principal"), "wss", "frame",
                                   delivered, len(frame) if delivered else 0, (monotonic() - sent) * 1000)
                return
            await send(message)
            if kind == "http.response.start":
                success = 200 <= message["status"] < 400
            elif kind == "http.response.body":
                size += len(message.get("body", b""))
            elif kind == "websocket.accept":
                accepted = success = True
                metrics.socket(scope.get("state", {}).get("integration_principal"), 1)
            elif kind == "websocket.close" and message.get("code", 1000) not in (1000, 1001):
                success = False

        try:
            await self.app(scope, receive, capture)
        except BaseException:
            success = False
            raise
        finally:
            principal = scope.get("state", {}).get("integration_principal")
            if socket:
                if accepted:
                    metrics.socket(principal, -1)
                metrics.record(principal, "wss", "session", accepted and success, 0, (monotonic() - start) * 1000)
            else:
                metrics.record(principal, "api", category(path), success, size, (monotonic() - start) * 1000)
