"""Push mode: a gateway behind NAT connects out to the sidecar; collectors reach it over that connection."""
import asyncio
import socket
import threading
import time

import httpx
import pytest
import uvicorn
import yaml
from fastapi import FastAPI, Header, HTTPException

from swch_metrics.client.config import ConfigStore, GatewayCfg, validate
from swch_metrics.client.engine import Engine
from swch_metrics.client.gateway import GatewayClient, GatewayError
from swch_metrics.client.relay import HUB, relay_name
from swch_metrics.client.server import create_app
from swch_metrics.gateway import registrar as R
from swch_metrics.gateway import relay as GR

from test_multicluster import TOKEN, raw_cfg

PI_KEY = "pi-api-key"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class Server(uvicorn.Server):
    def install_signal_handlers(self):
        pass


def serve(app, port):
    srv = Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", ws="websockets"))
    th = threading.Thread(target=srv.run, daemon=True)
    th.start()
    for _ in range(100):
        if srv.started:
            return srv
        time.sleep(0.05)
    raise RuntimeError("server did not start")


def pi_gateway():
    """Stands in for the gateway on the Raspberry Pi (its local port, API key enforced)."""
    app = FastAPI()

    def key(x_api_key):
        if x_api_key != PI_KEY:
            raise HTTPException(401, "bad key")

    @app.get("/health")
    def health(x_api_key: str | None = Header(None)):
        key(x_api_key)
        return {"status": "ok"}

    @app.get("/pods/status/raw")
    def pods(namespace: str | None = None, x_api_key: str | None = Header(None)):
        key(x_api_key)
        return [{"namespace": namespace, "pod": "p1", "status": {"phase": "Running"}}]

    @app.get("/energy/metrics")
    def energy(format: str = "json", x_api_key: str | None = Header(None)):
        key(x_api_key)
        if format == "prometheus":
            from fastapi.responses import PlainTextResponse
            return PlainTextResponse('pipower_power_watts{backend="pmic"} 4.8\n')
        return {"samples": [{"node": "raspberrypi5-3", "name": "pipower_power_watts", "value": 4.8}]}
    return app


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setenv("REGISTRATION_TOKEN", TOKEN)
    monkeypatch.setattr("swch_metrics.client.relay.CONNECT_WAIT_S", 0.5)
    (tmp_path / "client.yaml").write_text(yaml.safe_dump(raw_cfg(tmp_path, [])))
    store = ConfigStore(str(tmp_path / "client.yaml"))
    store.load()
    side_port, pi_port = free_port(), free_port()
    side = serve(create_app(store, Engine(validate(store.raw))), side_port)
    pi = serve(pi_gateway(), pi_port)
    yield store, side_port, pi_port
    side.should_exit = pi.should_exit = True


def test_relay_url_and_payload(monkeypatch):
    assert GR.relay_url("http://193.225.251.34/swch-metrics-ui/api/register") == \
        "ws://193.225.251.34/swch-metrics-ui/api/relay"
    assert GR.relay_url("https://ems.example/x/api/register/") == "wss://ems.example/x/api/relay"
    monkeypatch.setenv("CONNECT_MODE", "push")
    monkeypatch.setenv("CLUSTER_NAME", "raspberrypi5-3")
    monkeypatch.setenv("PUBLIC_URL", "http://192.168.1.82/swch-metrics")
    p = R.registration_payload({})
    assert p["url"] == "relay://raspberrypi5-3" and p["connect_mode"] == "push"
    monkeypatch.setenv("CONNECT_MODE", "pull")
    assert R.registration_payload({})["url"] == "http://192.168.1.82/swch-metrics"
    assert relay_name("relay://raspberrypi5-3") == "raspberrypi5-3" and relay_name("http://x") is None


def test_push_mode_end_to_end(setup):
    store, side_port, pi_port = setup
    side = f"http://127.0.0.1:{side_port}"
    # 1. the Pi registers as relay://<cluster> (same token as today)
    r = httpx.post(f"{side}/api/register", headers={"Authorization": f"Bearer {TOKEN}"},
                   json={"url": "relay://raspberrypi5-3", "api_key": PI_KEY, "cluster_name": "raspberrypi5-3",
                         "cluster_uid": "uid-pi5", "connect_mode": "push"})
    assert r.status_code == 200 and r.json()["action"] == "registered", r.text
    assert store.raw["gateways"][0]["url"] == "relay://raspberrypi5-3"

    gw = GatewayClient(GatewayCfg(id="raspberrypi5-3", url="relay://raspberrypi5-3", api_key=PI_KEY, timeout=10))

    async def calls():
        return (await gw.get("/pods/status/raw", {"namespace": "optimusddc"}),
                await gw.get("/energy/metrics", {"format": "prometheus"}))

    # 2. not connected yet: a clear error, not a hang
    with pytest.raises(GatewayError, match="not connected"):
        asyncio.run(gw.get("/health"))

    # 3. the Pi connects out; the sidecar's requests now reach it over that connection
    bad = GR.RelayClient(f"ws://127.0.0.1:{side_port}/api/relay", "wrong-token", lambda: "raspberrypi5-3",
                         local_base=f"http://127.0.0.1:{pi_port}")
    bad.start()
    time.sleep(1.0)
    assert bad.status()["state"] in ("reconnecting", "starting") and "raspberrypi5-3" not in HUB.conns
    bad.stop()

    rc = GR.RelayClient(f"ws://127.0.0.1:{side_port}/api/relay", TOKEN, lambda: "raspberrypi5-3",
                        local_base=f"http://127.0.0.1:{pi_port}")
    rc.start()
    for _ in range(50):
        if rc.status()["state"] == "connected" and "raspberrypi5-3" in HUB.conns:
            break
        time.sleep(0.1)
    assert rc.status()["state"] == "connected"
    pods, text = asyncio.run(calls())
    assert pods == [{"namespace": "optimusddc", "pod": "p1", "status": {"phase": "Running"}}]
    assert text == 'pipower_power_watts{backend="pmic"} 4.8\n'
    # the gateway's own API key still applies through the relay
    wrong = GatewayClient(GatewayCfg(id="x", url="relay://raspberrypi5-3", api_key="nope"))
    with pytest.raises(GatewayError, match="HTTP 401"):
        asyncio.run(wrong.get("/health"))
    st = httpx.get(f"{side}/api/relays").json()["raspberrypi5-3"]
    assert st["connected"] and st["requests"] >= 3 and st["hello"]["name"] == "raspberrypi5-3"
    gws = httpx.get(f"{side}/api/gateways").json()
    row = gws if isinstance(gws, list) else gws.get("gateways", gws)
    row = next(g for g in row if g["id"] == "raspberrypi5-3")
    assert row["mode"] == "push" and row["relay"]["connected"]
    rc.stop()


def test_relay_rejects_bad_token(setup):
    _, side_port, _ = setup
    import websockets.sync.client as ws
    with pytest.raises(Exception):
        with ws.connect(f"ws://127.0.0.1:{side_port}/api/relay?name=x",
                        additional_headers={"Authorization": "Bearer wrong"}) as c:
            c.recv(timeout=2)
