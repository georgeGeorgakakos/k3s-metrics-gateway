"""Energy: native power / energy readings of every node, passed through unchanged.

Two layers, kept apart on purpose:

* **Native** (``/energy/metrics``, ``/energy/plugs``): values exactly as the hardware or its
  vendor tool reports them -- RAPL joule counters, PMIC / INA3221 rail volts and amps,
  BMC (IPMI DCMI) watts, NVIDIA NVML watts, smart-plug watts and energy totals. The gateway
  only filters and labels them (node, exporter, unit, ``quality="measured"``); it never
  computes a new value.
* **Derived** (``/energy/estimates``, off unless ``ENERGY_DERIVED=true``): estimates for nodes
  that have no native source -- PowerJoular's model on Raspberry Pi 4 and older, and the Cloud
  Carbon Footprint linear model for VMs. Every value is labelled ``quality="estimated"`` and
  ``method=...``.

Exporters are discovered as pods labelled ``swarmchestrate.eu/energy-exporter=true`` in
``ENERGY_NAMESPACE`` (default ``swch-energy``); the port and path come from the pod
annotations ``swarmchestrate.eu/energy-port`` and ``swarmchestrate.eu/energy-path``.
Nodes are described by the labels the energy-probe sets through Node Feature Discovery.
"""
from __future__ import annotations

import logging
import os
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import requests

from . import netdata as _netdata
import yaml
from prometheus_client.parser import text_string_to_metric_families

log = logging.getLogger("swch.gateway.energy")

ENERGY_NAMESPACE = os.getenv("ENERGY_NAMESPACE", "swch-energy")
PLUGS_CONFIGMAP = os.getenv("ENERGY_PLUGS_CONFIGMAP", "swch-energy-plugs")
EXPORTER_SELECTOR = "swarmchestrate.eu/energy-exporter=true"
PORT_ANNOTATION = "swarmchestrate.eu/energy-port"
PATH_ANNOTATION = "swarmchestrate.eu/energy-path"
SCRAPE_TIMEOUT = float(os.getenv("ENERGY_SCRAPE_TIMEOUT", "5"))

NFD = "feature.node.kubernetes.io/"
NODE_LABELS = {"power_source": NFD + "power-source", "board": NFD + "energy-board",
               "gpu": NFD + "energy-gpu", "bmc": NFD + "energy-bmc"}

# Metric families that carry a native reading (or describe one). Override with
# ENERGY_NATIVE_PREFIXES (comma-separated) if a site has other native exporters.
NATIVE_PREFIXES: tuple[str, ...] = tuple(p for p in os.getenv("ENERGY_NATIVE_PREFIXES", ",".join((
    "node_rapl_",                    # RAPL energy counters, joules (node_exporter rapl)
    "node_hwmon_power",              # hwmon power sensors, watts (ACPI power meter, ARM servers)
    "node_hwmon_in_volts",           # hwmon rail voltage (Jetson INA3221 ...)
    "node_hwmon_curr_amps",          # hwmon rail current (Jetson INA3221 ...)
    "node_hwmon_chip_names",         # which chip a hwmon series belongs to
    "node_hwmon_sensor_label",       # rail names (VDD_IN, VDD_CPU_GPU_CV ...)
    "pi_pmic_rail_",                 # Raspberry Pi 5 PMIC rails, volts / amps (vcgencmd)
    "ipmi_dcmi_power_consumption",   # BMC power reading, watts (IPMI DCMI)
    "ipmi_power_watts",              # BMC power sensors, watts (IPMI SDR)
    "nvidia_smi_power_draw_watts",   # GPU power, watts (NVML)
    "energy_power_source_info",      # what the energy-probe detected on the node
    "pipower_",                      # pipower with backend="pmic" only (Pi 5 family: sum of PMIC rail V x I)
))).split(",") if p)
# Estimates made by ready-made tools on the node, passed through like native readings but only via
# /energy/estimates: pipower with backend="model" and PowerJoular (Raspberry Pi 4 and older), Cloud Energy
# (swch-vm-power, nodes in VMs).
DERIVED_PREFIXES: tuple[str, ...] = ("pipower_", "powerjoular_", "cloud_energy_")
CLOUD_ENERGY_POWER = "cloud_energy_power_watts"
# pipower (PiEnergyMetrics_estimator) labels every series with how it got the value: backend="pmic" is a
# measurement (Pi 5 / 500 / CM5), backend="model" an estimate (Pi 4 / 400 / 3). pipower_up / pipower_info of a
# node where pipower could not start carry backend="none" and are served with the estimates.
PIPOWER_PREFIX = "pipower_"
PIPOWER_MEASURED_BACKENDS = ("pmic",)

# Units are read from the metric name (Prometheus naming convention), never computed.
_UNITS = (("_joules_total", "J"), ("_joules", "J"), ("_watts", "W"), ("_watt", "W"),
          ("_volts", "V"), ("_amps", "A"), ("_watt_hours_total", "Wh"),
          ("_watt_minutes_total", "Wmin"), ("_kilowatt_hours_total", "kWh"), ("_megahertz", "MHz"),
          ("_celsius", "Cel"), ("_ratio", "1"), ("_seconds", "s"))

# Cloud Carbon Footprint coefficients (W per vCPU at 0 % and 100 % utilisation) per provider,
# used only by the derived layer. Source: cloudcarbonfootprint.org/docs/methodology.
CCF_VCPU_WATTS: dict[str, tuple[float, float]] = {
    "aws": (0.74, 3.5), "azure": (0.78, 3.76), "gce": (0.71, 4.26), "gcp": (0.71, 4.26),
}
CCF_MEMORY_W_PER_GB = 0.392
# ARM nodes (kubernetes.io/arch arm64 / arm): CCF's "Graviton" / "Graviton2" row of coefficients-aws-use.csv
# (cloud-carbon-coefficients). CCF has no ARM row for Azure or GCP, so it is used for every ARM node.
# CCF gives Graviton the same values as AMD EPYC 2nd Gen.
CCF_ARM_VCPU_WATTS: tuple[float, float] = (0.4743, 1.6930)
ARM_ARCHES = ("arm64", "arm", "aarch64")

http_get: Callable[..., Any] = requests.get   # replaced in tests


def derived_enabled() -> bool:
    return os.getenv("ENERGY_DERIVED", "false").lower() in ("1", "true", "yes", "on")


def unit_of(name: str) -> str | None:
    for suffix, unit in _UNITS:
        if name.endswith(suffix):
            return unit
    return None


# --------------------------------------------------------------------------- #
# Discovery                                                                    #
# --------------------------------------------------------------------------- #
def exporter_pods(k) -> list[dict[str, Any]]:
    """Running exporter pods of the energy namespace: name, node, IP, port, path."""
    data = k.get(f"/api/v1/namespaces/{ENERGY_NAMESPACE}/pods", params={"labelSelector": EXPORTER_SELECTOR})
    out = []
    for p in data.get("items", []):
        md, st = p["metadata"], p.get("status", {})
        ann = md.get("annotations") or {}
        if st.get("phase") != "Running" or not st.get("podIP") or PORT_ANNOTATION not in ann:
            continue
        out.append({"pod": md["name"], "node": p.get("spec", {}).get("nodeName"),
                    "exporter": (md.get("labels") or {}).get("app.kubernetes.io/name", md["name"]),
                    "ip": st["podIP"], "port": int(ann[PORT_ANNOTATION]),
                    "path": ann.get(PATH_ANNOTATION, "/metrics")})
    return out


def node_sources(k) -> list[dict[str, Any]]:
    """Per node: what the energy-probe detected, and which exporters run there."""
    pods = exporter_pods(k)
    nd_by_node = {a["node"]: a for a in _netdata.scan(k)["agents"]} if _netdata.enabled() else {}
    out = []
    for n in k.get("/api/v1/nodes")["items"]:
        md = n["metadata"]
        lbl = md.get("labels", {})
        info = {key: lbl.get(label) for key, label in NODE_LABELS.items()}
        pid = n.get("spec", {}).get("providerID", "")
        native = [s for s in (
            "rapl" if info["power_source"] == "rapl" else None,
            "pmic" if info["power_source"] == "pmic" else None,
            "hwmon" if info["power_source"] == "hwmon" else None,
            "bmc" if info["bmc"] not in (None, "none") else None,
            "gpu" if info["gpu"] not in (None, "none") else None,
        ) if s]
        nd = nd_by_node.get(md["name"])
        if nd and nd["power_series"] and (_netdata.MODE == "always" or not native):
            native.append("netdata")
        out.append({"node": md["name"], **info,
                    "netdata": ({k_: nd[k_] for k_ in ("url", "via", "version", "power_series", "power_contexts")}
                                if nd else None),
                    "provider": pid.split("://", 1)[0] if "://" in pid else None,
                    "instance_type": lbl.get("node.kubernetes.io/instance-type"),
                    "arch": (n.get("status", {}).get("nodeInfo", {}).get("architecture")
                             or lbl.get("kubernetes.io/arch")),
                    "native_sources": native,
                    "has_native_power": bool(native),
                    "exporters": sorted(p["exporter"] for p in pods if p["node"] == md["name"]),
                    "labelled": info["power_source"] is not None})
    return out


# --------------------------------------------------------------------------- #
# Native readings                                                              #
# --------------------------------------------------------------------------- #
def _scrape(pod: dict[str, Any]) -> str:
    r = http_get(f"http://{pod['ip']}:{pod['port']}{pod['path']}", timeout=SCRAPE_TIMEOUT)
    r.raise_for_status()
    return r.text


def _samples_from(pod: dict[str, Any], text: str, prefixes: tuple[str, ...], quality: str,
                  metric: str | None) -> list[dict[str, Any]]:
    out = []
    for fam in text_string_to_metric_families(text):
        for s in fam.samples:
            if s.name.endswith("_created") or not s.name.startswith(prefixes):
                continue
            if metric and not s.name.startswith(metric):
                continue
            if s.name.startswith(PIPOWER_PREFIX) and \
                    (s.labels.get("backend") in PIPOWER_MEASURED_BACKENDS) != (quality == "measured"):
                continue                     # pipower: measured readings in one layer, estimates in the other
            out.append({"node": pod["node"], "exporter": pod["exporter"], "name": s.name,
                        "labels": dict(s.labels), "value": s.value, "type": fam.type,
                        "unit": unit_of(s.name), "quality": quality})
    return out


def collect(k, prefixes: tuple[str, ...], quality: str, node: str | None = None,
            exporter: str | None = None, metric: str | None = None) -> dict[str, Any]:
    pods = [p for p in exporter_pods(k)
            if (not node or p["node"] == node) and (not exporter or p["exporter"] == exporter)]

    def one(p):
        try:
            return _samples_from(p, _scrape(p), prefixes, quality, metric), None
        except Exception as e:  # noqa: BLE001
            return [], {"pod": p["pod"], "node": p["node"], "exporter": p["exporter"],
                        "error": f"{type(e).__name__}: {e}"[:300]}

    samples, errors = [], []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for s, err in ex.map(one, pods):
            samples += s
            if err:
                errors.append(err)
    n_exp = len(pods)
    # Netdata agents: native readings of nodes that use Netdata (see netdata.py for the mode)
    if quality == "measured" and _netdata.enabled() and (not exporter or exporter == "netdata"):
        use = {s_["node"] for s_ in node_sources(k) if "netdata" in s_["native_sources"]}
        nd = _netdata.scan(k)
        for s_ in nd["samples"]:
            if s_["node"] in use and (not node or s_["node"] == node) and (not metric or s_["name"].startswith(metric)):
                samples.append(s_)
        n_exp += sum(1 for a in nd["agents"] if a["node"] in use and (not node or a["node"] == node))
        errors += [e for e in nd["errors"] if e["node"] in use]
    return {"namespace": ENERGY_NAMESPACE, "exporters": n_exp, "samples": samples, "errors": errors}


def to_exposition(samples: list[dict[str, Any]]) -> str:
    """Samples back to Prometheus text, with node/exporter labels added (values untouched)."""
    lines = []
    for s in samples:
        lbl = {**s["labels"], "node": s["node"] or "", "exporter": s["exporter"], "quality": s["quality"]}
        if s.get("method"):
            lbl["method"] = s["method"]
        body = ",".join('{}="{}"'.format(k, str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " "))
                        for k, v in sorted(lbl.items()))
        lines.append(f"{s['name']}{{{body}}} {s['value']!r}")
    return "\n".join(lines) + ("\n" if lines else "")


# --------------------------------------------------------------------------- #
# Smart plugs (native watts at the wall, read from the device's own API)       #
# --------------------------------------------------------------------------- #
def _dig(obj: Any, path: str) -> Any:
    for part in path.split("."):
        if isinstance(obj, list):
            obj = obj[int(part)] if part.isdigit() and int(part) < len(obj) else None
        elif isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return None
    return obj


# kind -> (request path, {metric name: field path}). Field values are copied as-is, native units.
PLUG_KINDS: dict[str, tuple[str, dict[str, str]]] = {
    "shelly-gen2": ("/rpc/Switch.GetStatus?id={channel}", {
        "smartplug_power_watts": "apower", "smartplug_voltage_volts": "voltage",
        "smartplug_current_amps": "current", "smartplug_energy_watt_hours_total": "aenergy.total"}),
    "shelly-gen1": ("/status", {
        "smartplug_power_watts": "meters.{channel}.power",
        "smartplug_energy_watt_minutes_total": "meters.{channel}.total"}),
    "tasmota": ("/cm?cmnd=Status%2010", {
        "smartplug_power_watts": "StatusSNS.ENERGY.Power", "smartplug_voltage_volts": "StatusSNS.ENERGY.Voltage",
        "smartplug_current_amps": "StatusSNS.ENERGY.Current",
        "smartplug_energy_kilowatt_hours_total": "StatusSNS.ENERGY.Total"}),
}


def plug_config(k) -> list[dict[str, Any]]:
    try:
        cm = k.get(f"/api/v1/namespaces/{ENERGY_NAMESPACE}/configmaps/{PLUGS_CONFIGMAP}")
    except Exception:  # noqa: BLE001  (no plugs configured)
        return []
    doc = yaml.safe_load((cm.get("data") or {}).get("plugs.yaml") or "") or {}
    return [p for p in (doc.get("plugs") or []) if isinstance(p, dict) and p.get("url")]


def read_plugs(k) -> dict[str, Any]:
    plugs = plug_config(k)

    def one(p):
        kind = p.get("kind", "shelly-gen2")
        if kind not in PLUG_KINDS:
            return [], {"plug": p.get("id"), "error": f"unknown kind '{kind}' (use {sorted(PLUG_KINDS)})"}
        ch = str(p.get("channel", 0))
        path, fields = PLUG_KINDS[kind]
        try:
            r = http_get(p["url"].rstrip("/") + path.format(channel=ch), timeout=SCRAPE_TIMEOUT)
            r.raise_for_status()
            data = r.json()
        except Exception as e:  # noqa: BLE001
            return [], {"plug": p.get("id"), "node": p.get("node"), "error": f"{type(e).__name__}: {e}"[:300]}
        out = []
        for name, field in fields.items():
            v = _dig(data, field.format(channel=ch))
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out.append({"node": p.get("node"), "exporter": f"smartplug/{kind}", "name": name,
                            "labels": {"plug": str(p.get("id", p["url"]))}, "value": float(v),
                            "type": "counter" if name.endswith("_total") else "gauge",
                            "unit": unit_of(name), "quality": "measured"})
        return out, None

    samples, errors = [], []
    with ThreadPoolExecutor(max_workers=8) as ex:
        for s, err in ex.map(one, plugs):
            samples += s
            if err:
                errors.append(err)
    return {"plugs": len(plugs), "samples": samples, "errors": errors}


# --------------------------------------------------------------------------- #
# Derived layer: estimates for nodes without a native source                   #
# --------------------------------------------------------------------------- #
def coefficient_set(provider: str | None, arch: str | None = None) -> str:
    """Which CCF row is used: 'arm-graviton' for ARM nodes, else the provider ('aws' for unknown ones)."""
    if (arch or "").lower() in ARM_ARCHES:
        return "arm-graviton"
    p = (provider or "").lower()
    return p if p in CCF_VCPU_WATTS else "aws"


def _coeffs(provider: str | None, arch: str | None = None) -> tuple[float, float, float]:
    cs = coefficient_set(provider, arch)
    lo, hi = CCF_ARM_VCPU_WATTS if cs == "arm-graviton" else CCF_VCPU_WATTS[cs]
    return (float(os.getenv("ENERGY_CCF_MIN_WATTS", lo)), float(os.getenv("ENERGY_CCF_MAX_WATTS", hi)),
            float(os.getenv("ENERGY_CCF_MEMORY_W_PER_GB", CCF_MEMORY_W_PER_GB)))


def ccf_estimate(vcpus: float, cpu_utilization: float, memory_gb: float,
                 provider: str | None, arch: str | None = None) -> tuple[float, dict[str, Any]]:
    """Cloud Carbon Footprint linear model:
    W = vCPUs x (min + u x (max - min)) + memory_GB x W_per_GB."""
    lo, hi, mem = _coeffs(provider, arch)
    u = min(max(cpu_utilization, 0.0), 1.0)
    w = vcpus * (lo + u * (hi - lo)) + memory_gb * mem
    custom = any(os.getenv(v) for v in ("ENERGY_CCF_MIN_WATTS", "ENERGY_CCF_MAX_WATTS"))
    return round(w, 3), {"min_w_per_vcpu": lo, "max_w_per_vcpu": hi, "memory_w_per_gb": mem,
                         "coefficients": "override" if custom else coefficient_set(provider, arch)}


def estimates(k, nodes_usage: list[dict[str, Any]], node_capacity: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """``nodes_usage``: rows of /nodes/usage; ``node_capacity``: node -> {vcpus, memory_gb}."""
    sources = {s["node"]: s for s in node_sources(k)}
    targets = {n for n, s in sources.items() if not s["has_native_power"]}
    out: list[dict[str, Any]] = []

    rpi = {n for n in targets if sources[n].get("board") in ("rpi", "rpi5")}
    if rpi:
        pp = collect(k, DERIVED_PREFIXES, "estimated", metric=PIPOWER_PREFIX)
        for s in pp["samples"]:
            if s["node"] in rpi:
                out.append(dict(s, method="pipower-model"))
        pj = collect(k, DERIVED_PREFIXES, "estimated", metric="powerjoular_")
        for s in pj["samples"]:
            if s["node"] in rpi:
                out.append(dict(s, method="powerjoular"))

    # Nodes in VMs: the Cloud Energy model (swch-vm-power DaemonSet) when it publishes a power value,
    # otherwise the CCF linear model below. Its info series is passed through either way, so a
    # node waiting for a host description (status="needs-host-spec") is visible.
    modelled: set[str] = set()
    vms = targets - rpi
    if vms:
        ce = collect(k, DERIVED_PREFIXES, "estimated", metric="cloud_energy_")
        for s in ce["samples"]:
            if s["node"] in vms:
                out.append(dict(s, method="cloud-energy-xgboost"))
                if s["name"] == CLOUD_ENERGY_POWER:
                    modelled.add(s["node"])

    usage = {u["node"]: u for u in nodes_usage}
    for n in sorted(vms - modelled):
        u, cap = usage.get(n), node_capacity.get(n)
        if not u or not cap or not cap.get("vcpus"):
            continue
        util = (u["cpu_millicores"] or 0) / (cap["vcpus"] * 1000)
        arch = sources[n].get("arch")
        w, coeff = ccf_estimate(cap["vcpus"], util, cap.get("memory_gb") or 0, sources[n].get("provider"), arch)
        out.append({"node": n, "exporter": "gateway", "name": "energy_estimated_power_watts",
                    "labels": {"provider": sources[n].get("provider") or "unknown", "arch": arch or "unknown",
                               "coefficients": coeff["coefficients"]},
                    "value": w, "type": "gauge", "unit": "W", "quality": "estimated", "method": "ccf-linear",
                    "inputs": {"vcpus": cap["vcpus"], "cpu_utilization": round(util, 4),
                               "memory_gb": cap.get("memory_gb"), **coeff}})
    return {"enabled": True, "nodes_without_native_power": sorted(targets), "samples": out}
