#!/usr/bin/env python3
"""pipower -> node_exporter textfile, for every Raspberry Pi node of a k3s cluster.

Runs ``pipower watch --format json`` (PiEnergyMetrics_estimator) and copies every field of every sample,
unchanged, into one Prometheus textfile (``$OUT``, default /textfile/pipower.prom). node_exporter publishes
the file; the gateway serves the values with quality="measured" when pipower measured them (backend="pmic",
Raspberry Pi 5 / 500 / CM5) and quality="estimated", method="pipower-model" when pipower estimated them
(backend="model", Raspberry Pi 4 / 400 / 3).

    pipower JSON field   metric                                   unit
    watts                pipower_power_watts                      W
    util                 pipower_cpu_utilization_ratio            0..1
    freq_mhz             pipower_arm_frequency_megahertz          MHz
    core_v               pipower_core_volts                       V
    temp_c               pipower_soc_temperature_celsius          °C
    throttled            pipower_throttled_flags                  get_throttled bit mask (bits 0-3: "now")
    ts                   pipower_sample_timestamp_seconds         Unix time of the sample
    (description)        pipower_info{board, profile, ...} 1      board, constants and their source
    (state)              pipower_up                               1 while pipower produces samples

Every series carries the label backend="pmic" | "model". No value is converted, rounded or combined.

Per-node constants (Pi 4 and older) come from $NODES_FILE (ConfigMap swch-energy-pipower):
    default: {}
    nodes:
      pi4-01: {p_idle: 2.6, p_max: 6.3, v_max: 0.9}     # from a meter, or `pipower calibrate`
      pi4-02: {profile: pi4-rpiltd}
A host calibration file written by `sudo PIPOWER_CONFIG=/etc/pipower/config.json pipower calibrate` on the
Pi is read too (PIPOWER_CONFIG points at it through the host root mount); the ConfigMap wins over it.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

log = logging.getLogger("pipower-textfile")

OUT = Path(os.getenv("OUT", "/textfile/pipower.prom"))
INTERVAL = os.getenv("INTERVAL", "5")
NODE = os.getenv("NODE_NAME", "")
NODES_FILE = Path(os.getenv("NODES_FILE", "/etc/swch-pipower/nodes.yaml"))
BACKEND = os.getenv("BACKEND", "auto")
PIPOWER = os.getenv("PIPOWER_BIN", "pipower")
COMMIT = os.getenv("PIPOWER_COMMIT", "unknown")
RETRY_S = float(os.getenv("RETRY_SECONDS", "60"))

# JSON field of a pipower sample -> (metric, HELP text)
FIELDS: list[tuple[str, str, str]] = [
    ("watts", "pipower_power_watts",
     "Board power from pipower: PMIC sum of rail V*I (backend=pmic, measured) or its model (backend=model, estimated)."),
    ("util", "pipower_cpu_utilization_ratio", "Whole-system CPU utilisation over the sample interval, from /proc/stat."),
    ("freq_mhz", "pipower_arm_frequency_megahertz", "Actual ARM clock, vcgencmd measure_clock arm."),
    ("core_v", "pipower_core_volts", "Core voltage, vcgencmd measure_volts core."),
    ("temp_c", "pipower_soc_temperature_celsius", "SoC temperature, vcgencmd measure_temp."),
    ("throttled", "pipower_throttled_flags",
     "vcgencmd get_throttled bit mask; any of bits 0-3 set means under-voltage or throttling now."),
    ("ts", "pipower_sample_timestamp_seconds", "Unix time at which pipower took the sample."),
]


def _esc(v: Any) -> str:
    return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")


def _labels(d: dict[str, Any]) -> str:
    return "{" + ",".join(f'{k}="{_esc(v)}"' for k, v in d.items()) + "}"


def node_overrides(node: str, path: Path = NODES_FILE) -> dict[str, Any]:
    """nodes.yaml: {default: {...}, nodes: {<node>: {...}}}; keys p_idle, p_max, v_max, profile, backend."""
    if not path.exists():
        return {}
    import yaml
    doc = yaml.safe_load(path.read_text()) or {}
    out = dict(doc.get("default") or {})
    out.update((doc.get("nodes") or {}).get(node) or {})
    return out


def command(ovr: dict[str, Any]) -> list[str]:
    cmd = PIPOWER.split() + ["watch", "--format", "json", "-i", str(INTERVAL),
                             "--backend", str(ovr.get("backend") or BACKEND)]
    for key, flag in (("p_idle", "--p-idle"), ("p_max", "--p-max"), ("v_max", "--v-max"), ("profile", "--profile")):
        if ovr.get(key) not in (None, ""):
            cmd += [flag, str(ovr[key])]
    return cmd


def describe(ovr: dict[str, Any]) -> dict[str, str]:
    """Board and model constants as pipower resolves them (published profile < host calibration < ConfigMap)."""
    try:
        from pipower import __version__, model, sources
        board = sources.board_model()
        prof = model.resolve_profile(board, ovr.get("p_idle"), ovr.get("p_max"), ovr.get("v_max"), ovr.get("profile"))
        return {"board": board, "profile": prof.name, "profile_source": prof.source,
                "p_idle": str(prof.p_idle), "p_max": str(prof.p_max), "v_max": str(prof.v_max or ""),
                "pipower_version": __version__}
    except Exception as e:  # noqa: BLE001
        return {"board": "unknown", "error": f"{type(e).__name__}: {e}"[:200]}


def render(sample: dict[str, Any] | None, info: dict[str, str], up: int) -> str:
    backend = (sample or {}).get("backend") or "none"
    base = {"backend": backend}
    lines = ["# HELP pipower_up 1 while pipower (PiEnergyMetrics_estimator) produces samples on this node.",
             "# TYPE pipower_up gauge", f"pipower_up{_labels(base)} {up}",
             "# HELP pipower_info Board, model constants and their source as pipower resolved them.",
             "# TYPE pipower_info gauge",
             f"pipower_info{_labels({**base, **info, 'pipower_commit': COMMIT, 'interval_seconds': INTERVAL})} 1"]
    for field, metric, help_ in FIELDS:
        v = (sample or {}).get(field)
        if v is None or isinstance(v, bool) or not isinstance(v, (int, float)):
            continue
        lines += [f"# HELP {metric} {help_}", f"# TYPE {metric} gauge", f"{metric}{_labels(base)} {v!r}"]
    return "\n".join(lines) + "\n"


def write(text: str, out: Path = OUT) -> None:
    tmp = out.with_suffix(out.suffix + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, out)


def run_once(ovr: dict[str, Any]) -> int:
    info = describe(ovr)
    cmd = command(ovr)
    log.info("node %s: %s", NODE or "?", " ".join(cmd))
    log.info("board %s, profile %s (P_idle=%s W, P_max=%s W, V_max=%s, %s)", info.get("board"), info.get("profile"),
             info.get("p_idle"), info.get("p_max"), info.get("v_max") or "-", info.get("profile_source"))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    n = 0
    assert proc.stdout is not None
    for line in proc.stdout:
        try:
            sample = json.loads(line)
        except ValueError:
            continue
        write(render(sample, info, 1))
        n += 1
        if n == 1:
            log.info("first sample: backend=%s watts=%s", sample.get("backend"), sample.get("watts"))
    rc = proc.wait()
    err = (proc.stderr.read() if proc.stderr else "").strip()
    log.warning("pipower exited (rc=%s) after %d samples: %s", rc, n, err[-500:])
    write(render(None, {**info, "error": (err.splitlines() or ["exited"])[-1][:200]}, 0))
    return rc


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stderr)
    while True:
        run_once(node_overrides(NODE))
        time.sleep(RETRY_S)


if __name__ == "__main__":
    main()
