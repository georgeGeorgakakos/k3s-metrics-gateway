"""Push mode, sidecar side: gateways that cannot be reached from the EMS host connect out to it.

A gateway behind NAT (an edge device on a LAN, e.g. a Raspberry Pi at 192.168.x.y) registers with
``url: relay://<cluster>`` and keeps one WebSocket open to ``/api/relay`` on this sidecar, authenticated with the
registration token. Every request a collector makes to that gateway (``GatewayClient``) travels over this
connection, and the gateway answers on the same connection. Nothing connects to the device: the only connection
is the one the device opened, the same direction as its registration.

Frames are JSON text:
    sidecar -> gateway   {"id": 7, "method": "GET", "path": "/pods/status/raw?namespace=x", "headers": {...}, "body": "<base64>"}
    gateway -> sidecar   {"id": 7, "status": 200, "headers": {...}, "body": "<base64>"}
                         {"hello": {"name": ..., "gateway_version": ...}}          (once, after connecting)
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import json
import logging
import os
import time
from typing import Any

import httpx

log = logging.getLogger("swch.client.relay")

SCHEME = "relay://"
CONNECT_WAIT_S = float(os.getenv("RELAY_CONNECT_WAIT", "8"))      # wait for a (re)connecting gateway
REQUEST_TIMEOUT_S = float(os.getenv("RELAY_REQUEST_TIMEOUT", "60"))
_FORWARD_HEADERS = ("x-api-key", "accept", "content-type")


def relay_name(url: str) -> str | None:
    if not url.startswith(SCHEME):
        return None
    return url[len(SCHEME):].strip("/") or None


class _Conn:
    def __init__(self, name: str, ws: Any, peer: str) -> None:
        self.name, self.ws, self.peer = name, ws, peer
        self.loop = asyncio.get_running_loop()
        self.pending: dict[int, asyncio.Future] = {}
        self.ids = itertools.count(1)
        self.lock = asyncio.Lock()
        self.since = time.time()
        self.requests = 0
        self.hello: dict[str, Any] = {}

    async def call(self, method: str, path: str, headers: dict[str, str], body: bytes,
                   timeout: float) -> tuple[int, dict[str, str], bytes]:
        rid = next(self.ids)
        fut = self.loop.create_future()
        self.pending[rid] = fut
        msg = {"id": rid, "method": method, "path": path,
               "headers": {k: v for k, v in headers.items() if k.lower() in _FORWARD_HEADERS}}
        if body:
            msg["body"] = base64.b64encode(body).decode()
        try:
            async with self.lock:
                await self.ws.send_text(json.dumps(msg))
            self.requests += 1
            r = await asyncio.wait_for(fut, timeout)
        finally:
            self.pending.pop(rid, None)
        return int(r.get("status", 502)), r.get("headers") or {}, base64.b64decode(r.get("body") or "")

    def deliver(self, msg: dict[str, Any]) -> None:
        if "hello" in msg:
            self.hello = msg["hello"] or {}
            return
        fut = self.pending.get(msg.get("id"))
        if fut is not None and not fut.done():
            fut.set_result(msg)

    def fail_all(self, why: str) -> None:
        for fut in self.pending.values():
            if not fut.done():
                fut.set_exception(httpx.ReadError(why))


class RelayHub:
    """Open gateway connections by relay name; one per name (a reconnect replaces the old one)."""

    def __init__(self) -> None:
        self.conns: dict[str, _Conn] = {}
        self.history: dict[str, dict[str, Any]] = {}

    async def serve(self, name: str, ws: Any, peer: str = "") -> None:
        """Run one accepted WebSocket until it closes (called by the /api/relay endpoint)."""
        conn = _Conn(name, ws, peer)
        old = self.conns.get(name)
        self.conns[name] = conn
        if old is not None:
            old.fail_all("replaced by a new connection")
        self.history[name] = {"connected_at": conn.since, "peer": peer, "disconnected_at": None}
        log.info("relay %s connected from %s", name, peer or "?")
        try:
            while True:
                text = await ws.receive_text()
                try:
                    conn.deliver(json.loads(text))
                except ValueError:
                    log.warning("relay %s: bad frame ignored", name)
        except Exception as e:  # noqa: BLE001  - WebSocketDisconnect and friends
            log.info("relay %s disconnected: %s", name, type(e).__name__)
        finally:
            conn.fail_all("gateway disconnected")
            if self.conns.get(name) is conn:
                del self.conns[name]
                self.history[name]["disconnected_at"] = time.time()

    async def _wait(self, name: str, wait: float) -> _Conn | None:
        """The connection, waiting up to `wait` s for a gateway that is (re)connecting (any event loop)."""
        end = time.monotonic() + wait
        while name not in self.conns and time.monotonic() < end:
            await asyncio.sleep(0.2)
        return self.conns.get(name)

    async def request(self, name: str, method: str, path: str, headers: dict[str, str], body: bytes = b"",
                      timeout: float = REQUEST_TIMEOUT_S) -> tuple[int, dict[str, str], bytes]:
        conn = await self._wait(name, CONNECT_WAIT_S)
        if conn is None:
            raise httpx.ConnectError(f"push-mode gateway '{name}' is not connected to this sidecar "
                                     f"(it connects out to /api/relay)")
        if conn.loop is asyncio.get_running_loop():
            return await conn.call(method, path, headers, body, timeout)
        fut = asyncio.run_coroutine_threadsafe(conn.call(method, path, headers, body, timeout), conn.loop)
        return await asyncio.wrap_future(fut)

    def status(self) -> dict[str, Any]:
        out = {}
        for name, h in self.history.items():
            c = self.conns.get(name)
            out[name] = {"connected": c is not None, "peer": h.get("peer"),
                         "connected_at": _iso(h.get("connected_at")) if c else None,
                         "disconnected_at": _iso(h.get("disconnected_at")),
                         "requests": c.requests if c else None, "hello": c.hello if c else None}
        return out


HUB = RelayHub()


class RelayTransport(httpx.AsyncBaseTransport):
    """httpx transport for GatewayClient: sends each request over the gateway's open relay connection."""

    def __init__(self, name: str, hub: RelayHub = HUB, timeout: float = REQUEST_TIMEOUT_S) -> None:
        self.name, self.hub, self.timeout = name, hub, timeout

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        status, headers, content = await self.hub.request(
            self.name, request.method, request.url.raw_path.decode(), dict(request.headers), body, self.timeout)
        return httpx.Response(status, headers=headers, content=content, request=request)


def _iso(ts: float | None) -> str | None:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else None
