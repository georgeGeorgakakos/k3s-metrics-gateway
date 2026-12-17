"""Push mode, gateway side: connect out to the EMS sidecar instead of waiting to be reached.

For a gateway that the EMS host cannot open (an edge device behind NAT, e.g. a Raspberry Pi on a LAN):
CONNECT_MODE=push. The gateway registers as ``relay://<cluster>`` and keeps one WebSocket open to the sidecar's
``/api/relay`` (same host and token as the registration). The sidecar sends each request of its collectors over
that connection; this client runs it against the gateway itself (http://127.0.0.1:$PORT, the same request
Traefik would pass, API key included) and sends the answer back. Nothing on the network has to accept a
connection to the device.

Environment:
  CONNECT_MODE    pull (default: the sidecar opens PUBLIC_URL) | push
  RELAY_URL       ws(s)://.../api/relay. Default: derived from the first REGISTER_URL (/api/register -> /api/relay)
  REGISTER_TOKEN  sent as the bearer token, as for the registration
  PORT            the gateway's own port (default 8000)
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import threading
import time
from typing import Any, Callable

import httpx

from .. import __version__

log = logging.getLogger("swch.gateway.relay")

_FORWARD = ("x-api-key", "accept", "content-type")
_RETURN = ("content-type",)


def push_mode() -> bool:
    return os.getenv("CONNECT_MODE", "pull").strip().lower() in ("push", "relay", "outbound")


def relay_url(register_url: str | None = None) -> str | None:
    if os.getenv("RELAY_URL"):
        return os.environ["RELAY_URL"]
    first = (register_url or os.getenv("REGISTER_URL", "")).split(",")[0].strip()
    if not first:
        return None
    base = first[: -len("/api/register")] if first.rstrip("/").endswith("/api/register") else first.rstrip("/")
    base = base.rstrip("/")
    if base.startswith("https://"):
        return "wss://" + base[len("https://"):] + "/api/relay"
    if base.startswith("http://"):
        return "ws://" + base[len("http://"):] + "/api/relay"
    return base + "/api/relay"


def _connect(url: str, headers: dict[str, str]):
    try:                                         # websockets >= 13
        from websockets.asyncio.client import connect
        return connect(url, additional_headers=headers, max_size=None, ping_interval=20, ping_timeout=20,
                       open_timeout=15, close_timeout=5)
    except ImportError:                          # older websockets
        import websockets
        return websockets.connect(url, extra_headers=headers, max_size=None, ping_interval=20, ping_timeout=20,
                                  open_timeout=15, close_timeout=5)


class RelayClient(threading.Thread):
    """Background thread: keep the push connection open, answer the sidecar's requests, reconnect on loss."""

    def __init__(self, url: str, token: str | None, name_fn: Callable[[], str | None],
                 local_base: str | None = None) -> None:
        super().__init__(daemon=True, name="relay")
        self.url, self.token, self.name_fn = url, token, name_fn
        self.local_base = local_base or f"http://127.0.0.1:{os.getenv('PORT', '8000')}"
        self.state: dict[str, Any] = {"state": "starting", "url": url}
        self.requests = 0
        self._stop = threading.Event()

    @classmethod
    def from_env(cls, name_fn) -> "RelayClient | None":
        if not push_mode():
            return None
        url = relay_url()
        if not url:
            log.warning("CONNECT_MODE=push but no RELAY_URL / REGISTER_URL: push mode off")
            return None
        return cls(url, os.getenv("REGISTER_TOKEN") or None, name_fn)

    # ------------------------------------------------------------------ loop
    def run(self) -> None:
        asyncio.run(self._main())

    async def _main(self) -> None:
        delay = 1.0
        while not self._stop.is_set():
            name = self.name_fn()
            if not name:
                self.state.update(state="waiting", error="no cluster name yet (set CLUSTER_NAME)")
                await asyncio.sleep(5)
                continue
            target = f"{self.url}{'&' if '?' in self.url else '?'}name={name}"
            headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
            headers["X-Relay-Name"] = name
            try:
                async with _connect(target, headers) as ws, \
                        httpx.AsyncClient(base_url=self.local_base, timeout=120) as http:
                    self.state = {"state": "connected", "url": self.url, "name": name,
                                  "connected_at": _now(), "error": None}
                    log.info("push mode: connected to %s as '%s'", self.url, name)
                    delay = 1.0
                    lock = asyncio.Lock()
                    await ws.send(json.dumps({"hello": {"name": name, "gateway_version": __version__}}))
                    tasks: set[asyncio.Task] = set()
                    async for raw in ws:
                        t = asyncio.create_task(self._answer(ws, lock, http, raw))
                        tasks.add(t)
                        t.add_done_callback(tasks.discard)
                reason = "closed by the sidecar"
            except Exception as e:  # noqa: BLE001
                reason = f"{type(e).__name__}: {e}"[:300]
            self.state.update(state="reconnecting", error=reason, disconnected_at=_now())
            log.info("push mode: connection to %s lost (%s); reconnecting in %.0f s", self.url, reason, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)

    async def _answer(self, ws, lock: asyncio.Lock, http: httpx.AsyncClient, raw: str | bytes) -> None:
        try:
            req = json.loads(raw)
        except ValueError:
            return
        if "id" not in req:
            return
        try:
            body = base64.b64decode(req.get("body") or "")
            headers = {k: v for k, v in (req.get("headers") or {}).items() if k.lower() in _FORWARD}
            r = await http.request(req.get("method", "GET"), req.get("path", "/"), headers=headers, content=body)
            out = {"id": req["id"], "status": r.status_code,
                   "headers": {k: v for k, v in r.headers.items() if k.lower() in _RETURN},
                   "body": base64.b64encode(r.content).decode()}
        except Exception as e:  # noqa: BLE001
            out = {"id": req["id"], "status": 502, "headers": {"content-type": "text/plain"},
                   "body": base64.b64encode(f"relay: {type(e).__name__}: {e}".encode()).decode()}
        self.requests += 1
        async with lock:
            await ws.send(json.dumps(out))

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict[str, Any]:
        return {**self.state, "requests": self.requests}


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
