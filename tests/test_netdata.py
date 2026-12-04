"""Netdata as an extra native energy source: detection (Helm child pods, host agents) and collection."""
import pytest
from fastapi.testclient import TestClient

from swch_metrics.gateway import app as A
from swch_metrics.gateway import energy as E
from swch_metrics.gateway import netdata as ND
from test_energy import NODES, R, fake_http_get, k  # noqa: F401  (k is a fixture)


def with_ip(n, ip):
    n["status"]["addresses"] = [{"type": "InternalIP", "address": ip}]
    return n


ALLMETRICS = {
    "ipmi.sensor_psu1_power": {"name": "ipmi.sensor_psu1_power", "family": "power", "context": "ipmi.sensor_power",
                               "units": "Watts", "dimensions": {"psu1": {"name": "PSU1", "value": 212.0}}},
    "cpu.powercap_intel_rapl_zone_package_0": {"family": "rapl", "context": "cpu.powercap_intel_rapl_zone",
                                               "units": "Watts", "dimensions": {"power": {"name": "power", "value": 41.5}}},
    "system.cpu": {"family": "cpu", "context": "system.cpu", "units": "percentage",
                   "dimensions": {"user": {"name": "user", "value": 12.0}}},
    "sensors.chip_energy": {"family": "energy", "context": "sensors.sensor_energy", "units": "J",
                            "dimensions": {"e": {"name": "energy1", "value": "n/a"}}},
}


def netdata_get(url, params=None, timeout=None):
    host = url.split("//", 1)[1].split("/", 1)[0]
    if host in ("10.0.0.21:19999", "10.0.0.31:19999"):           # vm-1 (Helm child, host network), x86-1 (host agent)
        if url.endswith("/api/v1/info"):
            return R(js={"version": "v2.13.0"})
        if url.endswith("/api/v1/allmetrics") and (params or {}).get("format") == "json":
            return R(js=ALLMETRICS)
    raise ConnectionError(url)


@pytest.fixture
def nd(monkeypatch, k):
    import copy
    nodes = [with_ip(copy.deepcopy(n), ip) for n, ip in zip(NODES, ("10.0.0.21", "10.0.0.31", "10.0.0.41", "10.0.0.51"))]
    k.objects["/api/v1/nodes"] = {"items": nodes}
    k.objects["/api/v1/pods"] = {"items": [
        {"metadata": {"name": "netdata-child-abcde", "namespace": "netdata",
                      "labels": {"app": "netdata", "role": "child"}},
         "spec": {"nodeName": "vm-1", "hostNetwork": True},
         "status": {"phase": "Running", "hostIP": "10.0.0.21", "podIP": "10.0.0.21"}}]}
    monkeypatch.setenv("TOPOLOGY_ENABLED", "false")
    monkeypatch.setenv("ATTACH_EMS_SIDECAR", "false")
    monkeypatch.setattr(A, "k8s", lambda: k)
    monkeypatch.setattr(A, "API_KEY", None)
    monkeypatch.setattr(E, "http_get", fake_http_get)
    monkeypatch.setattr(ND, "http_get", netdata_get)
    ND.reset_cache()
    with TestClient(A.app) as c:
        yield c


def test_unit_suffix():
    assert ND.unit_suffix("Watts") == "watts" and ND.unit_suffix("mW") == "milliwatts"
    assert ND.unit_suffix("kilowatt-hours") == "kilowatt_hours" and ND.unit_suffix("J") == "joules"
    assert ND.unit_suffix("percentage") is None and ND.unit_suffix(None) is None


def test_detection_pod_and_host_agent(nd):
    r = nd.get("/energy/netdata").json()
    agents = {a["node"]: a for a in r["agents"]}
    assert set(agents) == {"vm-1", "x86-1"}                     # pi5-1 and pi4-1 answer nothing
    assert agents["vm-1"]["via"] == "pod netdata/netdata-child-abcde" and agents["vm-1"]["version"] == "v2.13.0"
    assert agents["x86-1"]["via"] == "host agent (node IP)"
    assert agents["vm-1"]["power_series"] == 2                   # two Watts charts; % and the "n/a" value are skipped
    assert agents["vm-1"]["power_contexts"] == ["cpu.powercap_intel_rapl_zone", "ipmi.sensor_power"]
    # auto: used only where no other native source exists
    assert agents["vm-1"]["used_as_native_source"] is True
    assert agents["x86-1"]["used_as_native_source"] is False


def test_auto_mode_native_values_unchanged_and_no_estimate(nd, monkeypatch):
    src = {s["node"]: s for s in nd.get("/energy/sources").json()}
    assert src["vm-1"]["native_sources"] == ["netdata"] and src["vm-1"]["has_native_power"]
    assert "netdata" not in src["x86-1"]["native_sources"] and src["x86-1"]["netdata"]["power_series"] == 2
    m = nd.get("/energy/metrics?exporter=netdata").json()
    by = {x["name"]: x for x in m["samples"]}
    assert set(by) == {"netdata_ipmi_sensor_power_watts", "netdata_cpu_powercap_intel_rapl_zone_watts"}
    p = by["netdata_ipmi_sensor_power_watts"]
    assert p["value"] == 212.0 and p["node"] == "vm-1" and p["quality"] == "measured" and p["unit"] == "Watts"
    assert p["labels"] == {"chart": "ipmi.sensor_psu1_power", "dimension": "PSU1", "family": "power",
                           "context": "ipmi.sensor_power"}
    assert all(x["node"] == "vm-1" for x in m["samples"])
    prom = nd.get("/energy/metrics?exporter=netdata&format=prometheus").text
    assert 'netdata_ipmi_sensor_power_watts{' in prom and 'exporter="netdata"' in prom
    monkeypatch.setenv("ENERGY_DERIVED", "true")
    est = nd.get("/energy/estimates").json()
    assert "vm-1" not in est["nodes_without_native_power"]       # Netdata made it a measured node


def test_always_and_off(nd, monkeypatch):
    monkeypatch.setattr(ND, "MODE", "always")
    ND.reset_cache()
    src = {s["node"]: s for s in nd.get("/energy/sources").json()}
    assert "netdata" in src["x86-1"]["native_sources"] and "rapl" in src["x86-1"]["native_sources"]
    nodes = {x["node"] for x in nd.get("/energy/metrics?exporter=netdata").json()["samples"]}
    assert nodes == {"vm-1", "x86-1"}
    monkeypatch.setattr(ND, "MODE", "off")
    ND.reset_cache()
    src = {s["node"]: s for s in nd.get("/energy/sources").json()}
    assert src["vm-1"]["native_sources"] == [] and src["vm-1"]["netdata"] is None
    assert nd.get("/energy/netdata").json()["agents"] == []


def test_series_keys_keep_netdata_series_apart():
    from swch_metrics.client.collectors.builtin import Energy
    c = Energy.__new__(Energy)
    a = c.instance_of({"node": "vm-1", "labels": {"chart": "ipmi.sensor_psu1_power", "dimension": "PSU1"}})
    b = c.instance_of({"node": "vm-1", "labels": {"chart": "ipmi.sensor_psu2_power", "dimension": "PSU2"}})
    assert a != b and a.startswith("vm-1/")
