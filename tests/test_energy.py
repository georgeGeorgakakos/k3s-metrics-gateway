"""Energy endpoints (native pass-through, smart plugs, derived estimates) and the energy collector."""
import asyncio
import copy

import httpx
import pytest
from fastapi.testclient import TestClient

from swch_metrics.client import config as C
from swch_metrics.client.collectors import build
from swch_metrics.client.gateway import GatewayClient
from swch_metrics.gateway import app as A
from swch_metrics.gateway import energy as E
from swch_metrics.gateway import topology

from conftest import BASE, NODE, FakeK8s

NFD = "feature.node.kubernetes.io/"


def node(name, labels=None, provider="", cpu="4", mem="8Gi"):
    n = copy.deepcopy(NODE)
    n["metadata"]["name"] = name
    n["metadata"]["labels"] = {**n["metadata"]["labels"], **(labels or {})}
    n["spec"]["providerID"] = provider
    n["status"]["capacity"] = {"cpu": cpu, "memory": mem}
    return n


NODES = [
    node("vm-1", provider="aws:///eu-west-1a/i-1"),                                    # cloud VM, no native source
    node("x86-1", {NFD + "power-source": "rapl", NFD + "energy-gpu": "nvidia", NFD + "energy-bmc": "ipmi"}),
    node("pi5-1", {NFD + "power-source": "pmic", NFD + "energy-board": "rpi5"}),
    node("pi4-1", {NFD + "power-source": "none", NFD + "energy-board": "rpi"}),
]


def pod(name, node_, exporter, ip, port, phase="Running"):
    return {"metadata": {"name": name, "labels": {"app.kubernetes.io/name": exporter,
                                                  "swarmchestrate.eu/energy-exporter": "true"},
                         "annotations": {E.PORT_ANNOTATION: str(port)}},
            "spec": {"nodeName": node_}, "status": {"phase": phase, "podIP": ip}}


PODS = {"items": [
    pod("ne-x86", "x86-1", "node-exporter", "10.42.0.10", 9100),
    pod("ne-pi5", "pi5-1", "node-exporter", "10.42.0.11", 9100),
    pod("ne-pi4", "pi4-1", "node-exporter", "10.42.0.12", 9100),
    pod("gpu-x86", "x86-1", "nvidia-gpu-exporter", "10.42.0.13", 9835),
    pod("ipmi-x86", "x86-1", "ipmi-exporter", "10.42.0.14", 9290),
    pod("ne-broken", "vm-1", "node-exporter", "10.42.0.99", 9100),
    pod("ne-pending", "vm-1", "node-exporter", "10.42.0.98", 9100, phase="Pending"),
]}

TEXT = {
    "10.42.0.10:9100": """# TYPE node_rapl_package_joules_total counter
node_rapl_package_joules_total{index="0",path="/sys/class/powercap/intel-rapl:0"} 123456.789
# TYPE node_rapl_dram_joules_total counter
node_rapl_dram_joules_total{index="0",path="/sys/class/powercap/intel-rapl:0:0"} 2345.5
# TYPE node_cpu_seconds_total counter
node_cpu_seconds_total{cpu="0",mode="idle"} 99
# TYPE energy_power_source_info gauge
energy_power_source_info{source="rapl",board="none",gpu="nvidia",bmc="ipmi"} 1
""",
    "10.42.0.11:9100": """# TYPE pi_pmic_rail_volts gauge
pi_pmic_rail_volts{rail="VDD_CORE"} 0.72
# TYPE pi_pmic_rail_amps gauge
pi_pmic_rail_amps{rail="VDD_CORE"} 1.95
""",
    "10.42.0.12:9100": """# TYPE powerjoular_total_power_watts gauge
powerjoular_total_power_watts 3.2
""",
    "10.42.0.13:9835": """# TYPE nvidia_smi_power_draw_watts gauge
nvidia_smi_power_draw_watts{uuid="GPU-1"} 71.5
""",
    "10.42.0.14:9290": """# TYPE ipmi_dcmi_power_consumption_watts gauge
ipmi_dcmi_power_consumption_watts 212
""",
}

PLUG_JSON = {
    "http://10.0.0.50/rpc/Switch.GetStatus?id=0": {"id": 0, "apower": 6.1, "voltage": 231.2, "current": 0.04,
                                                   "aenergy": {"total": 1532.4, "by_minute": [1, 2, 3]}},
    "http://10.0.0.51/cm?cmnd=Status%2010": {"StatusSNS": {"ENERGY": {"Power": 4, "Voltage": 230,
                                                                      "Current": 0.03, "Total": 1.25}}},
}
PLUGS_YAML = """plugs:
  - {id: plug-pi4, node: pi4-1, url: http://10.0.0.50, kind: shelly-gen2}
  - {id: plug-vm,  node: vm-1,  url: http://10.0.0.51, kind: tasmota}
  - {id: plug-bad, node: vm-1,  url: http://10.0.0.52, kind: zigbee}
"""


class R:
    def __init__(self, text=None, js=None, status=200):
        self.text, self._js, self.status_code = text, js, status

    def json(self):
        return self._js

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def fake_http_get(url, timeout=None):
    if url in PLUG_JSON:
        return R(js=PLUG_JSON[url])
    hostport = url.split("//", 1)[1].split("/", 1)[0]
    if hostport in TEXT:
        return R(text=TEXT[hostport])
    raise ConnectionError(f"connection refused: {url}")


@pytest.fixture
def k():
    fk = FakeK8s({
        "/api/v1/nodes": {"items": NODES},
        f"/api/v1/namespaces/{E.ENERGY_NAMESPACE}/pods": PODS,
        f"/api/v1/namespaces/{E.ENERGY_NAMESPACE}/configmaps/{E.PLUGS_CONFIGMAP}": {"data": {"plugs.yaml": PLUGS_YAML}},
        "/apis/metrics.k8s.io/v1beta1/nodes": {"items": [
            {"metadata": {"name": "vm-1"}, "usage": {"cpu": "2", "memory": "4Gi"}}]},
        "/api/v1/nodes/vm-1/proxy/stats/summary": BASE["/api/v1/nodes/n1/proxy/stats/summary"],
    })
    return fk


@pytest.fixture
def client(monkeypatch, k):
    monkeypatch.setenv("TOPOLOGY_ENABLED", "false")
    monkeypatch.setenv("ATTACH_EMS_SIDECAR", "false")
    monkeypatch.setattr(A, "k8s", lambda: k)
    monkeypatch.setattr(A, "API_KEY", None)
    monkeypatch.setattr(E, "http_get", fake_http_get)
    with TestClient(A.app) as c:
        yield c


# ------------------------------------------------------------------ gateway
def test_sources_per_node(client):
    s = {r["node"]: r for r in client.get("/energy/sources").json()}
    assert s["x86-1"]["native_sources"] == ["rapl", "bmc", "gpu"] and s["x86-1"]["has_native_power"]
    assert s["x86-1"]["exporters"] == ["ipmi-exporter", "node-exporter", "nvidia-gpu-exporter"]
    assert s["pi5-1"]["native_sources"] == ["pmic"]
    assert not s["pi4-1"]["has_native_power"] and s["pi4-1"]["board"] == "rpi"
    assert not s["vm-1"]["labelled"] and s["vm-1"]["provider"] == "aws"


def test_native_metrics_pass_through_unchanged(client):
    r = client.get("/energy/metrics").json()
    by = {(x["node"], x["name"]): x for x in r["samples"]}
    rapl = by[("x86-1", "node_rapl_package_joules_total")]
    assert rapl["value"] == 123456.789 and rapl["unit"] == "J" and rapl["quality"] == "measured"
    assert rapl["type"] == "counter" and rapl["labels"]["path"] == "/sys/class/powercap/intel-rapl:0"
    assert by[("pi5-1", "pi_pmic_rail_volts")]["value"] == 0.72 and by[("pi5-1", "pi_pmic_rail_volts")]["unit"] == "V"
    assert by[("pi5-1", "pi_pmic_rail_amps")]["unit"] == "A"
    assert by[("x86-1", "nvidia_smi_power_draw_watts")]["value"] == 71.5
    assert by[("x86-1", "ipmi_dcmi_power_consumption_watts")]["unit"] == "W"
    # not energy, and not native: filtered out
    assert ("x86-1", "node_cpu_seconds_total") not in by
    assert ("pi4-1", "powerjoular_total_power_watts") not in by
    # the pending pod is skipped, the unreachable one is reported, not fatal
    assert r["exporters"] == 6 and [e["pod"] for e in r["errors"]] == ["ne-broken"]


def test_native_metrics_filters_and_prometheus_format(client):
    r = client.get("/energy/metrics?node=x86-1&metric=node_rapl_").json()
    assert {x["name"] for x in r["samples"]} == {"node_rapl_package_joules_total", "node_rapl_dram_joules_total"}
    assert {x["name"] for x in client.get("/energy/metrics?exporter=nvidia-gpu-exporter").json()["samples"]} \
        == {"nvidia_smi_power_draw_watts"}
    text = client.get("/energy/metrics?format=prometheus&node=x86-1&metric=node_rapl_package").text
    assert text.startswith("node_rapl_package_joules_total{")
    assert 'node="x86-1"' in text and 'quality="measured"' in text and text.strip().endswith("123456.789")


def test_plugs_native_fields(client):
    r = client.get("/energy/plugs").json()
    by = {(x["labels"]["plug"], x["name"]): x["value"] for x in r["samples"]}
    assert by[("plug-pi4", "smartplug_power_watts")] == 6.1
    assert by[("plug-pi4", "smartplug_energy_watt_hours_total")] == 1532.4
    assert by[("plug-vm", "smartplug_energy_kilowatt_hours_total")] == 1.25
    assert r["plugs"] == 3 and "unknown kind" in r["errors"][0]["error"]


def test_estimates_disabled_by_default(client):
    assert client.get("/energy/estimates").status_code == 409


def test_estimates_ccf_and_powerjoular(client, monkeypatch):
    monkeypatch.setenv("ENERGY_DERIVED", "true")
    r = client.get("/energy/estimates").json()
    assert r["nodes_without_native_power"] == ["pi4-1", "vm-1"]
    by = {x["node"]: x for x in r["samples"]}
    # vm-1: 4 vCPU at 50 % (2 of 4 cores), 8 GiB, AWS averages 0.74 / 3.5 W per vCPU, 0.392 W per GB
    expected = 4 * (0.74 + 0.5 * (3.5 - 0.74)) + (8 * 2**30 / 1e9) * 0.392
    assert by["vm-1"]["value"] == pytest.approx(expected, abs=1e-3)
    assert by["vm-1"]["quality"] == "estimated" and by["vm-1"]["method"] == "ccf-linear"
    assert by["vm-1"]["inputs"]["cpu_utilization"] == 0.5
    assert by["pi4-1"]["value"] == 3.2 and by["pi4-1"]["method"] == "powerjoular"
    assert "x86-1" not in by and "pi5-1" not in by     # native nodes are never estimated


def test_ccf_coefficients_override(monkeypatch):
    monkeypatch.setenv("ENERGY_CCF_MIN_WATTS", "1")
    monkeypatch.setenv("ENERGY_CCF_MAX_WATTS", "5")
    w, c = E.ccf_estimate(2, 0.25, 0, "azure")
    assert w == 2 * (1 + 0.25 * 4) and c["min_w_per_vcpu"] == 1


def test_capabilities_and_topology_list_energy(client, k, monkeypatch):
    caps = client.get("/capabilities").json()
    assert caps["energy exporters"] is True
    doc = topology.build_topology(k, caps)
    eps = {e["id"]: e for e in doc["endpoints"]}
    assert eps["energy_metrics"]["available"] is True and eps["energy_estimates"]["available"] is False
    n = {x["name"]: x for x in doc["nodes"]}
    assert n["x86-1"]["energy"]["power_source"] == "rapl" and n["x86-1"]["metrics"]["energy"].endswith("node=x86-1")


def test_unit_of():
    assert E.unit_of("node_hwmon_power_average_watt") == "W"
    assert E.unit_of("smartplug_energy_watt_minutes_total") == "Wmin"
    assert E.unit_of("energy_power_source_info") is None


# ------------------------------------------------------------------ client collector
GW_ENERGY = {
    "/energy/metrics": {"samples": [
        {"node": "x86-1", "exporter": "node-exporter", "name": "node_rapl_package_joules_total",
         "labels": {"index": "0"}, "value": 123456.789, "type": "counter", "unit": "J", "quality": "measured"},
        {"node": "pi5-1", "exporter": "node-exporter", "name": "pi_pmic_rail_amps",
         "labels": {"rail": "VDD_CORE"}, "value": 1.95, "type": "gauge", "unit": "A", "quality": "measured"}]},
    "/energy/estimates": {"samples": [
        {"node": "vm-1", "exporter": "gateway", "name": "energy_estimated_power_watts", "labels": {"provider": "aws"},
         "value": 11.85, "unit": "W", "quality": "estimated", "method": "ccf-linear"}]},
}

GW_ENERGY["/energy/netdata"] = {
    "mode": "auto", "selector": "app=netdata,role=child", "port": 19999, "probe_nodes": True, "errors": [],
    "agents": [
        {"node": "jetson-1", "url": "http://10.0.0.7:19999", "via": "helm-pod", "version": "v2.6.3",
         "power_series": 3, "power_contexts": ["sensors.power"], "error": None, "used_as_native_source": True},
        {"node": "x86-1", "url": "http://10.0.0.5:19999", "via": "host-probe", "version": "v2.6.3",
         "power_series": 0, "power_contexts": [], "error": "timeout", "used_as_native_source": False}]}


def _handler(request: httpx.Request) -> httpx.Response:
    if request.url.path in GW_ENERGY:
        return httpx.Response(200, json=GW_ENERGY[request.url.path])
    return httpx.Response(404, json={"detail": "nope"})


def _collect(params):
    cc = C.validate(C.DEFAULT_CONFIG)
    col = build(C.CollectorCfg(id="e", type="energy", params=params), cc)
    gw = GatewayClient(cc.gateways[0])
    return col, asyncio.run(col.collect(gw))


def test_energy_collector_native(monkeypatch):
    monkeypatch.setattr(GatewayClient, "transport", httpx.MockTransport(_handler))
    col, s = _collect({"layer": "native"})
    assert col.path() == "/energy/metrics"
    by = {x.metric: x for x in s}
    rapl = by["swch_k3s_node_rapl_package_joules_total"]
    assert rapl.value == 123456.789 and rapl.instance == "x86-1/0"
    assert rapl.labels["unit"] == "J" and rapl.labels["quality"] == "measured" and rapl.labels["index"] == "0"
    assert by["swch_k3s_pi_pmic_rail_amps"].labels["rail"] == "VDD_CORE"
    assert by["swch_k3s_pi_pmic_rail_amps"].instance == "pi5-1/VDD_CORE"


def test_energy_collector_estimates_and_filters(monkeypatch):
    monkeypatch.setattr(GatewayClient, "transport", httpx.MockTransport(_handler))
    col, s = _collect({"layer": "estimates"})
    assert col.path() == "/energy/estimates" and col.query() == {}
    assert s[0].labels["quality"] == "estimated" and s[0].labels["method"] == "ccf-linear"
    _, s = _collect({"layer": "native", "node": "pi5-1"})
    assert [x.metric for x in s] == ["swch_k3s_pi_pmic_rail_amps"]


def test_energy_collector_netdata_layer(monkeypatch):
    monkeypatch.setattr(GatewayClient, "transport", httpx.MockTransport(_handler))
    col, s = _collect({"layer": "netdata"})
    assert col.path() == "/energy/netdata" and col.query() == {}
    v = {(x.metric.removeprefix("swch_k3s_"), x.labels["node"]): x for x in s}
    assert v[("netdata_agent_up", "jetson-1")].value == 1 and v[("netdata_agent_up", "x86-1")].value == 0
    assert v[("netdata_agent_power_series", "jetson-1")].value == 3
    assert v[("netdata_agent_used_as_source", "jetson-1")].value == 1
    assert v[("netdata_agent_used_as_source", "x86-1")].value == 0
    j = v[("netdata_agent_up", "jetson-1")]
    assert j.labels["via"] == "helm-pod" and j.labels["mode"] == "auto" and j.instance == "jetson-1"
    _, s = _collect({"layer": "netdata", "node": "x86-1"})
    assert {x.labels["node"] for x in s} == {"x86-1"}


def test_default_config_has_energy_collectors():
    ids = {c["id"]: c for c in C.DEFAULT_CONFIG["collectors"]}
    assert ids["energy-netdata"]["params"]["layer"] == "netdata"
    assert ids["energy-native"]["params"]["layer"] == "native"
    assert ids["energy-estimates"]["enabled"] is False


# ------------------------------------------------------------------ Cloud Energy (swch-vm-power)
CE_TEXT = """# TYPE cloud_energy_info gauge
cloud_energy_info{status="ok",host_cpu="xeon gold 6230r",host_source="spec-sheet",chips="2",threads="104",vcpus="4",vhost_ratio="0.038462",model="cloud-energy-xgboost"} 1
# TYPE cloud_energy_power_watts gauge
cloud_energy_power_watts 9.123
# TYPE cloud_energy_host_power_watts gauge
cloud_energy_host_power_watts 237.2
# TYPE cloud_energy_joules_total counter
cloud_energy_joules_total 5000.5
"""
CE_NEEDS_SPEC = """# TYPE cloud_energy_info gauge
cloud_energy_info{status="needs-host-spec",host_cpu="xeon",host_source="unmatched",vcpus="2"} 1
"""


def test_estimates_prefer_cloud_energy_over_ccf(monkeypatch, k):
    k.objects["/api/v1/nodes"] = {"items": NODES + [node("vm-2"), node("vm-3", cpu="2", mem="4Gi")]}
    k.objects[f"/api/v1/namespaces/{E.ENERGY_NAMESPACE}/pods"] = {"items": PODS["items"] + [
        pod("ne-vm2", "vm-2", "node-exporter", "10.42.0.20", 9100),
        pod("ne-vm3", "vm-3", "node-exporter", "10.42.0.21", 9100)]}
    k.objects["/apis/metrics.k8s.io/v1beta1/nodes"] = {"items": [
        {"metadata": {"name": n}, "usage": {"cpu": "1", "memory": "1Gi"}} for n in ("vm-1", "vm-2", "vm-3")]}
    text = {**TEXT, "10.42.0.20:9100": CE_TEXT, "10.42.0.21:9100": CE_NEEDS_SPEC}

    def http_get(url, timeout=None):
        hostport = url.split("//", 1)[1].split("/", 1)[0]
        return R(text=text[hostport]) if hostport in text else fake_http_get(url, timeout)

    monkeypatch.setenv("ENERGY_DERIVED", "true")
    monkeypatch.setenv("TOPOLOGY_ENABLED", "false")
    monkeypatch.setenv("ATTACH_EMS_SIDECAR", "false")
    monkeypatch.setattr(A, "k8s", lambda: k)
    monkeypatch.setattr(A, "API_KEY", None)
    monkeypatch.setattr(E, "http_get", http_get)
    with TestClient(A.app) as c:
        r = c.get("/energy/estimates").json()
        prom = c.get("/energy/estimates?format=prometheus").text
    by = {(x["node"], x["name"]): x for x in r["samples"]}
    # vm-2: the model's value is passed through unchanged, and CCF is not computed for it
    p = by[("vm-2", "cloud_energy_power_watts")]
    assert p["value"] == 9.123 and p["unit"] == "W" and p["method"] == "cloud-energy-xgboost"
    assert p["quality"] == "estimated"
    assert by[("vm-2", "cloud_energy_joules_total")]["unit"] == "J"
    assert by[("vm-2", "cloud_energy_info")]["labels"]["host_cpu"] == "xeon gold 6230r"
    assert ("vm-2", "energy_estimated_power_watts") not in by
    # vm-3: host not identified -> info only, CCF fallback
    assert by[("vm-3", "cloud_energy_info")]["labels"]["status"] == "needs-host-spec"
    assert by[("vm-3", "energy_estimated_power_watts")]["method"] == "ccf-linear"
    # vm-1 (no exporter answering) still gets CCF
    assert by[("vm-1", "energy_estimated_power_watts")]["method"] == "ccf-linear"
    assert 'cloud_energy_power_watts{' in prom and 'method="cloud-energy-xgboost"' in prom


def test_cloud_energy_is_not_native(client, k, monkeypatch):
    assert not any(p.startswith("cloud_energy") for p in E.NATIVE_PREFIXES)
    assert "cloud_energy_" in E.DERIVED_PREFIXES


def test_ccf_arm_nodes_use_graviton_coefficients(monkeypatch, k):
    arm = node("arm-vm", {"kubernetes.io/arch": "arm64"}, provider="aws:///eu-west-1a/i-2")
    arm["status"].setdefault("nodeInfo", {})["architecture"] = "arm64"
    k.objects["/api/v1/nodes"] = {"items": NODES + [arm]}
    k.objects["/apis/metrics.k8s.io/v1beta1/nodes"] = {"items": [
        {"metadata": {"name": n}, "usage": {"cpu": "2", "memory": "1Gi"}} for n in ("vm-1", "arm-vm")]}
    monkeypatch.setenv("ENERGY_DERIVED", "true")
    monkeypatch.setenv("TOPOLOGY_ENABLED", "false")
    monkeypatch.setenv("ATTACH_EMS_SIDECAR", "false")
    monkeypatch.setattr(A, "k8s", lambda: k)
    monkeypatch.setattr(A, "API_KEY", None)
    monkeypatch.setattr(E, "http_get", fake_http_get)
    with TestClient(A.app) as c:
        r = c.get("/energy/estimates").json()
    by = {x["node"]: x for x in r["samples"] if x["name"] == "energy_estimated_power_watts"}
    a = by["arm-vm"]
    expected = 4 * (0.4743 + 0.5 * (1.6930 - 0.4743)) + (8 * 2**30 / 1e9) * 0.392
    assert a["value"] == pytest.approx(expected, abs=1e-3)
    assert a["labels"]["arch"] == "arm64" and a["labels"]["coefficients"] == "arm-graviton"
    assert a["inputs"]["coefficients"] == "arm-graviton"
    assert by["vm-1"]["labels"]["coefficients"] == "aws"
    assert E.coefficient_set("k3s", "amd64") == "aws" and E.coefficient_set("azure", None) == "azure"
    assert E.coefficient_set("gce", "arm64") == "arm-graviton"


# ------------------------------------------------------------------ pipower (PiEnergyMetrics_estimator)
PIPOWER_PI5 = """# TYPE pipower_up gauge
pipower_up{backend="pmic"} 1
# TYPE pipower_info gauge
pipower_info{backend="pmic",board="Raspberry Pi 5 Model B Rev 1.0",profile="Raspberry Pi 5 (Active Cooler)"} 1
# TYPE pipower_power_watts gauge
pipower_power_watts{backend="pmic"} 1.92408409473923
# TYPE pipower_soc_temperature_celsius gauge
pipower_soc_temperature_celsius{backend="pmic"} 48.2
"""
PIPOWER_PI4 = """# TYPE pipower_up gauge
pipower_up{backend="model"} 1
# TYPE pipower_power_watts gauge
pipower_power_watts{backend="model"} 2.6362745098039215
# TYPE pipower_cpu_utilization_ratio gauge
pipower_cpu_utilization_ratio{backend="model"} 0.009803921568627416
# TYPE pipower_arm_frequency_megahertz gauge
pipower_arm_frequency_megahertz{backend="model"} 1500.0
# TYPE pipower_throttled_flags gauge
pipower_throttled_flags{backend="model"} 0
"""


@pytest.fixture
def pipower_text(monkeypatch):
    monkeypatch.setitem(TEXT, "10.42.0.11:9100", TEXT["10.42.0.11:9100"] + PIPOWER_PI5)
    monkeypatch.setitem(TEXT, "10.42.0.12:9100", PIPOWER_PI4)


def test_pipower_pmic_is_native_model_is_estimate(client, monkeypatch, pipower_text):
    native = {(x["node"], x["name"]): x for x in client.get("/energy/metrics").json()["samples"]}
    p5 = native[("pi5-1", "pipower_power_watts")]
    assert p5["value"] == 1.92408409473923 and p5["unit"] == "W" and p5["quality"] == "measured"
    assert p5["labels"] == {"backend": "pmic"}
    assert native[("pi5-1", "pipower_soc_temperature_celsius")]["unit"] == "Cel"
    assert native[("pi5-1", "pipower_info")]["labels"]["board"].startswith("Raspberry Pi 5")
    assert not [s for (n, _), s in native.items() if n == "pi4-1"]          # model values are not native
    monkeypatch.setenv("ENERGY_DERIVED", "true")
    est = client.get("/energy/estimates").json()["samples"]
    by = {(x["node"], x["name"]): x for x in est}
    p4 = by[("pi4-1", "pipower_power_watts")]
    assert p4["value"] == 2.6362745098039215 and p4["quality"] == "estimated" and p4["method"] == "pipower-model"
    assert by[("pi4-1", "pipower_arm_frequency_megahertz")]["unit"] == "MHz"
    assert by[("pi4-1", "pipower_cpu_utilization_ratio")]["value"] == 0.009803921568627416
    assert not [x for x in est if x["node"] == "pi5-1"]                      # measured nodes are never estimated


def test_pipower_collector_keeps_backend_and_method(monkeypatch, pipower_text, k):
    monkeypatch.setattr(E, "http_get", fake_http_get)
    monkeypatch.setenv("ENERGY_DERIVED", "true")
    res = E.estimates(k, [], {})
    s = next(x for x in res["samples"] if x["name"] == "pipower_power_watts")
    text = E.to_exposition([s])
    assert 'backend="model"' in text and 'method="pipower-model"' in text and 'quality="estimated"' in text
