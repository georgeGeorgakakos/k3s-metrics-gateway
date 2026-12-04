"""Netdata as an additional native source of energy readings.

Netdata reads the same hardware sources as the exporters of the energy stack (RAPL powercap, IPMI, NVIDIA,
Jetson, hwmon/libsensors, Redfish). Where a Netdata agent already runs on a node, its power and energy charts are
served by the gateway like any other native reading: values unchanged, ``quality="measured"``,
``exporter="netdata"``. Nothing is computed here.

Detection (per node, cached for ``NETDATA_CACHE_SECONDS``):

1. **Pods**: running pods matching ``NETDATA_SELECTOR`` (default ``app=netdata,role=child``, the child DaemonSet of
   the official Helm chart) in any namespace, or any pod annotated ``swarmchestrate.eu/netdata: "true"``. Address:
   the node IP when the pod uses host networking (the chart's default), else the pod IP; port
   ``NETDATA_PORT`` (19999) or the pod annotation ``swarmchestrate.eu/netdata-port``.
2. **Host agent** (``NETDATA_PROBE_NODES``, default on): Netdata installed on the node itself (systemd). The
   gateway asks ``http://<node InternalIP>:<port>/api/v1/info`` and accepts an answer that has ``version``.

Collection: ``GET /api/v1/allmetrics?format=json`` (the latest value of every chart). A chart is kept when its
units are a power or energy unit (W, mW, kW, J, kJ, Wh, kWh); every dimension becomes one sample
``netdata_<context>_<unit>`` with the labels ``chart``, ``dimension``, ``family`` and ``context``.

Mode (``NETDATA``): ``auto`` (default) uses Netdata only for nodes that have no other native source, so the same
hardware is never counted twice; ``always`` uses it on every node where it is found; ``off`` disables it.
"""
from __future__ import annotations

import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import requests

MODE = os.getenv("NETDATA", "auto").lower()                      # auto | always | off
SELECTOR = os.getenv("NETDATA_SELECTOR", "app=netdata,role=child")
PORT = int(os.getenv("NETDATA_PORT", "19999"))
PROBE_NODES = os.getenv("NETDATA_PROBE_NODES", "true").lower() in ("1", "true", "yes", "on")
TIMEOUT = float(os.getenv("NETDATA_TIMEOUT", "3"))
CACHE_SECONDS = float(os.getenv("NETDATA_CACHE_SECONDS", "30"))
ANNOTATION = "swarmchestrate.eu/netdata"
PORT_ANNOTATION = "swarmchestrate.eu/netdata-port"

# Netdata units -> metric-name suffix (the unit itself is not changed)
UNITS = {"w": "watts", "watt": "watts", "watts": "watts", "mw": "milliwatts", "milliwatts": "milliwatts",
         "kw": "kilowatts", "kilowatts": "kilowatts", "j": "joules", "joules": "joules", "kj": "kilojoules",
         "kilojoules": "kilojoules", "wh": "watt_hours", "watt-hours": "watt_hours", "watthours": "watt_hours",
         "kwh": "kilowatt_hours", "kilowatt-hours": "kilowatt_hours"}

http_get: Callable[..., Any] = requests.get     # replaced in tests
_cache: dict[str, Any] = {"at": 0.0, "targets": None, "charts": {}}
_lock = threading.Lock()


def enabled() -> bool:
    return MODE in ("auto", "always")


def unit_suffix(units: str | None) -> str | None:
    return UNITS.get(re.sub(r"\s+", "", (units or "").lower()))


def _name(context: str, suffix: str) -> str:
    return "netdata_" + re.sub(r"[^a-zA-Z0-9_]", "_", context).strip("_").lower() + "_" + suffix


def _info(base: str) -> dict[str, Any] | None:
    try:
        r = http_get(base + "/api/v1/info", timeout=TIMEOUT)
        if getattr(r, "status_code", 200) >= 400:
            return None
        d = r.json()
        return d if isinstance(d, dict) and d.get("version") else None
    except Exception:  # noqa: BLE001
        return None


def _node_ips(k) -> dict[str, str]:
    out = {}
    for n in k.get("/api/v1/nodes").get("items", []):
        for a in n.get("status", {}).get("addresses", []):
            if a.get("type") == "InternalIP":
                out[n["metadata"]["name"]] = a["address"]
                break
    return out


def targets(k) -> list[dict[str, Any]]:
    """One entry per node where a Netdata agent answers: node, url, via, version."""
    found: dict[str, dict[str, Any]] = {}
    pods: list[dict[str, Any]] = []
    for sel in (SELECTOR, None):
        try:
            params = {"labelSelector": sel} if sel else None
            items = k.get("/api/v1/pods", params=params).get("items", [])
        except Exception:  # noqa: BLE001
            items = []
        for p in items:
            md, st, sp = p["metadata"], p.get("status", {}), p.get("spec", {})
            ann = md.get("annotations") or {}
            if sel is None and str(ann.get(ANNOTATION, "")).lower() != "true":
                continue
            if st.get("phase") != "Running" or not sp.get("nodeName"):
                continue
            ip = st.get("hostIP") if sp.get("hostNetwork") else st.get("podIP")
            if ip:
                port = int(ann.get(PORT_ANNOTATION) or PORT)
                pods.append({"node": sp["nodeName"], "url": f"http://{ip}:{port}",
                             "via": f"pod {md.get('namespace', '')}/{md['name']}"})
    for p in pods:
        found.setdefault(p["node"], p)
    if PROBE_NODES:
        try:
            ips = _node_ips(k)
        except Exception:  # noqa: BLE001
            ips = {}
        for node, ip in ips.items():
            if node not in found:
                found[node] = {"node": node, "url": f"http://{ip}:{PORT}", "via": "host agent (node IP)"}
    cand = list(found.values())

    def check(t):
        info = _info(t["url"])
        return {**t, "version": info.get("version")} if info else None

    with ThreadPoolExecutor(max_workers=8) as ex:
        return sorted([t for t in ex.map(check, cand) if t], key=lambda t: t["node"])


def power_charts(t: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """Power / energy samples of one Netdata agent, values as Netdata reports them."""
    try:
        r = http_get(t["url"] + "/api/v1/allmetrics", params={"format": "json"}, timeout=TIMEOUT * 3)
        if getattr(r, "status_code", 200) >= 400:
            return [], f"HTTP {r.status_code}"
        data = r.json()
    except Exception as e:  # noqa: BLE001
        return [], f"{type(e).__name__}: {e}"[:300]
    out = []
    for chart_id, ch in (data or {}).items():
        if not isinstance(ch, dict):
            continue
        suffix = unit_suffix(ch.get("units"))
        if not suffix:
            continue
        ctx = ch.get("context") or chart_id
        for dim_id, dim in (ch.get("dimensions") or {}).items():
            v = dim.get("value") if isinstance(dim, dict) else None
            if not isinstance(v, (int, float)) or isinstance(v, bool):
                continue
            out.append({"node": t["node"], "exporter": "netdata", "name": _name(ctx, suffix),
                        "labels": {"chart": chart_id, "dimension": str(dim.get("name") or dim_id),
                                   "family": str(ch.get("family") or ""), "context": ctx},
                        "value": float(v), "type": "gauge", "unit": ch.get("units"), "quality": "measured"})
    return out, None


def scan(k, refresh: bool = False) -> dict[str, Any]:
    """Cached: Netdata agents per node and their power / energy samples."""
    if not enabled():
        return {"mode": MODE, "agents": [], "samples": [], "errors": []}
    with _lock:
        if not refresh and _cache["targets"] is not None and time.monotonic() - _cache["at"] < CACHE_SECONDS:
            return _cache["result"]
        ts = targets(k)
        samples, errors, agents = [], [], []
        with ThreadPoolExecutor(max_workers=8) as ex:
            for t, (s, err) in zip(ts, ex.map(power_charts, ts)):
                samples += s
                agents.append({**t, "power_series": len(s),
                               "power_contexts": sorted({x["labels"]["context"] for x in s}), "error": err})
                if err:
                    errors.append({"node": t["node"], "url": t["url"], "error": err})
        res = {"mode": MODE, "agents": agents, "samples": samples, "errors": errors}
        _cache.update(at=time.monotonic(), targets=ts, result=res)
        return res


def reset_cache() -> None:
    with _lock:
        _cache.update(at=0.0, targets=None, result=None)
