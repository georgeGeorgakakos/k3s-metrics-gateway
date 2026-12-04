#!/usr/bin/env python3
"""swch-vm-power: power estimate for a k3s node that runs in a VM (no RAPL, no BMC, no sensor).

Model: Green Coding "Cloud Energy" (https://github.com/green-coding-solutions/cloud-energy, MIT),
an XGBoost regression trained on the SPECpower_ssj2008 results. This file does not change the
model: it imports Cloud Energy's own `train_model`, `infer_predictions` and `interpolate_predictions`.
What it adds is the part Cloud Energy cannot do inside a VM: describing the HOST.

  1. host CPU   /proc/cpuinfo "model name" of a VM is normally the physical CPU of the host.
                It is looked up in Cloud Energy's CPU data (spec-power-data: Intel and AMD spec sheets,
                then the SPECpower results) -> cores, threads, base clock, TDP, launch year.
                A per-node override (ConfigMap swch-vm-power-hosts) wins over the lookup.
  2. vhost ratio  vCPUs of this VM / hardware threads of the host  (Cloud Energy's --vhost-ratio).
  3. load       busy share of this VM's vCPUs from /proc/stat over INTERVAL seconds
                (user+nice+system+irq+softirq) / (that + idle + iowait); steal is left out.
  4. power      Cloud Energy predicts the HOST's wall power at 0,10,...,100 % load once at start;
                the value for the current load is interpolated linearly between those points
                (as Cloud Energy does) and multiplied by the vhost ratio.

If the host CPU cannot be identified (masked name such as "Intel(R) Xeon(R) Processor" or
"QEMU Virtual CPU") and no override is given, no power value is written: only
cloud_energy_info{status="needs-host-spec"}, and the gateway falls back to its CCF estimate.

Output (Prometheus text, node_exporter textfile collector):
  cloud_energy_power_watts              this VM's share of the host's power (W)
  cloud_energy_host_power_watts         the whole host at the same load (W), before the ratio
  cloud_energy_joules_total             cloud_energy_power_watts integrated over time since start (J)
  cloud_energy_cpu_utilization_ratio    load used for the prediction (0..1)
  cloud_energy_vhost_ratio              vCPUs / host threads
  cloud_energy_info{...}                every input of the model, status and source of the host data
"""
from __future__ import annotations

import csv
import logging
import os
import re
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

log = logging.getLogger("swch-vm-power")

CE_DIR = Path(os.getenv("CLOUD_ENERGY_DIR", "/opt/cloud-energy"))
SHEETS = CE_DIR / "spec-power-data" / "cpu-spec-sheets"
PROC = Path(os.getenv("PROC", "/proc"))
OUT = Path(os.getenv("OUT", "/textfile/cloud_energy.prom"))
INTERVAL = float(os.getenv("INTERVAL", "10"))
HOSTS_FILE = Path(os.getenv("HOSTS_FILE", "/etc/swch-vm-power/hosts.yaml"))
NODE = os.getenv("NODE_NAME", "")
CE_COMMIT = os.getenv("CLOUD_ENERGY_COMMIT", "unknown")


# --------------------------------------------------------------------------- #
# Host description                                                             #
# --------------------------------------------------------------------------- #
@dataclass
class Host:
    cpu: str = ""                 # normalised model, e.g. "xeon gold 6230r"
    make: Optional[str] = None    # intel | amd | ampere
    chips: Optional[int] = None
    cores: Optional[int] = None   # whole host (all chips), as in the SPECpower data
    threads: Optional[int] = None
    tdp: Optional[int] = None     # per chip, W
    freq_mhz: Optional[int] = None
    release_year: Optional[int] = None
    ram_gb: Optional[int] = None
    source: str = "unmatched"     # spec-sheet | override | spec-sheet+override | unmatched
    notes: list[str] = field(default_factory=list)


def norm(name: str) -> str:
    """'Intel(R) Xeon(R) Gold 6230R CPU @ 2.10GHz' -> 'xeon gold 6230r'."""
    s = name.lower()
    s = re.sub(r"\((r|tm)\)|®|™", " ", s)
    s = re.sub(r"@.*$", " ", s)
    s = re.sub(r"\b\d+(\.\d+)?\s*ghz\b", " ", s)
    s = re.sub(r"\b(intel|amd|processor|cpu|\d+-core)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def _num(text: str) -> Optional[float]:
    m = re.search(r"(\d+(?:\.\d+)?)", text or "")
    return float(m.group(1)) if m else None


def _year(text: str) -> Optional[int]:
    m = re.search(r"Q\d'(\d\d)", text or "")              # Intel: Q1'20
    if m:
        return 2000 + int(m.group(1))
    m = re.search(r"(20\d\d)", text or "")                  # AMD: 03/15/2021
    return int(m.group(1)) if m else None


def load_sheets(folder: Path = SHEETS) -> dict[str, dict[str, Any]]:
    """Normalised CPU name -> per-chip specs, from Cloud Energy's spec sheets."""
    table: dict[str, dict[str, Any]] = {}
    intel = folder / "intel.tsv"
    if intel.exists():
        for line in intel.read_text(encoding="utf-8").splitlines()[1:]:
            cols = [c.strip() for c in (line.split("\t") if "\t" in line else line.split("    "))]
            if len(cols) < 7:                               # fields are separated by exactly 4 spaces
                continue
            name, launch, cores, _turbo, base, _cache, tdp = cols[:7]
            c = _num(cores)
            if not c:
                continue
            key = norm(name)
            no_ht = bool(re.search(r"xeon 6\d{3}e\b|atom", key))   # E-core Xeon 6 / Atom: no Hyper-Threading
            table[key] = {"name": name, "make": "intel", "cores": int(c),
                          "threads": int(c) * (1 if no_ht else 2),
                          "freq_mhz": int(_num(base) * 1000) if _num(base) else None,
                          "tdp": int(_num(tdp)) if _num(tdp) else None,
                          "release_year": _year(launch),
                          "sockets": None}
    amd = folder / "amd_server.csv"
    if amd.exists():
        with amd.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                c, t = _num(r.get("# of CPU Cores", "")), _num(r.get("# of Threads", ""))
                if not c:
                    continue
                tdp = _num(r.get("Default TDP", "")) or _num(r.get("Default CPU Power", ""))
                table[norm(r["Name"])] = {
                    "name": r["Name"], "make": "amd", "cores": int(c), "threads": int(t or c),
                    "freq_mhz": int(_num(r.get("Base Clock", "")) * 1000) if _num(r.get("Base Clock", "")) else None,
                    "tdp": int(tdp) if tdp else None,
                    "release_year": _year(r.get("Launch Date", "")),
                    "sockets": r.get("Socket Count") or None}
    # Older parts (e.g. Broadwell E5 v4) are not in the vendor sheets but may be in the SPECpower
    # results themselves; use those only for CPUs the sheets do not know.
    spec = folder.parent / "data" / "spec_data_cleaned.csv"
    if spec.exists():
        with spec.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                key = norm(r.get("HW_CPUName", ""))
                chips = _num(r.get("CPUChips", ""))
                if not key or key in table or not chips:
                    continue
                cores, threads = _num(r.get("CPUCores", "")), _num(r.get("CPUThreads", ""))
                if not cores:
                    continue
                table[key] = {"name": r["HW_CPUName"], "make": r.get("CPUMake") or None,
                              "cores": int(cores / chips), "threads": int((threads or cores) / chips),
                              "freq_mhz": int(_num(r.get("HW_CPUFreq", "")) or 0) or None,
                              "tdp": int(_num(r.get("TDP", "")) or 0) or None,
                              "release_year": int(_num(r.get("Hardware_Availability_Year", "")) or 0) or None,
                              "sockets": None}
    return table


def default_chips(key: str, spec: dict[str, Any]) -> int:
    """Sockets of the host when nobody says otherwise: single-socket parts -> 1, else 2
    (dual-socket is the usual cloud/compute-node build; override per node if you know better)."""
    if spec.get("sockets") == "1P" or re.search(r"xeon (e|w)-|epyc \d{4}p\b|epyc 4\d{3}", key):
        return 1
    return 2


# ARM Linux has no "model name": the core is given as implementer + part number (MIDR fields).
ARM_IMPLEMENTERS = {"0x41": "ARM", "0xc0": "Ampere", "0x61": "Apple"}
ARM_PARTS = {("0x41", "0xd08"): "Cortex-A72", ("0x41", "0xd0b"): "Cortex-A76", ("0x41", "0xd0c"): "Neoverse-N1",
             ("0x41", "0xd40"): "Neoverse-V1", ("0x41", "0xd49"): "Neoverse-N2", ("0x41", "0xd4f"): "Neoverse-V2"}


def arm_core(text: str) -> str:
    """'ARM Neoverse-N1 (implementer 0x41, part 0xd0c)' from an ARM /proc/cpuinfo, '' elsewhere."""
    imp = re.findall(r"^CPU implementer\s*:\s*(\S+)$", text, re.M)
    part = re.findall(r"^CPU part\s*:\s*(\S+)$", text, re.M)
    if not imp or not part:
        return ""
    i, p = imp[0].lower(), part[0].lower()
    core = ARM_PARTS.get((i, p), "core")
    return f"{ARM_IMPLEMENTERS.get(i, 'ARM')} {core} (implementer {i}, part {p})"


def read_cpuinfo(proc: Path = PROC) -> tuple[str, int]:
    text = (proc / "cpuinfo").read_text(encoding="utf-8", errors="replace")
    names = re.findall(r"^model name\s*:\s*(.+)$", text, re.M)
    vcpus = len(re.findall(r"^processor\s*:", text, re.M))
    return (names[0].strip() if names else arm_core(text)), vcpus


def load_overrides(node: str, path: Path = HOSTS_FILE) -> dict[str, Any]:
    """hosts.yaml: {default: {...}, nodes: {<node>: {...}}}; keys as in Host (cpu, chips, cores,
    threads, tdp, freq_mhz, release_year, ram_gb, make) plus vhost_ratio."""
    if not path.exists():
        return {}
    import yaml
    doc = yaml.safe_load(path.read_text()) or {}
    out = dict(doc.get("default") or {})
    out.update((doc.get("nodes") or {}).get(node) or {})
    return out


def describe_host(model_name: str, sheets: dict[str, dict[str, Any]], ovr: dict[str, Any]) -> Host:
    key = norm(str(ovr.get("cpu") or model_name))
    h = Host(cpu=key)
    if "intel" in model_name.lower():
        h.make = "intel"
    elif "amd" in model_name.lower():
        h.make = "amd"
    elif model_name.lower().startswith("ampere"):
        h.make = "ampere"
    spec = sheets.get(key)
    if spec:
        chips = default_chips(key, spec)
        h.make, h.chips = spec["make"], chips
        h.cores, h.threads = spec["cores"] * chips, spec["threads"] * chips
        h.tdp, h.freq_mhz, h.release_year = spec["tdp"], spec["freq_mhz"], spec["release_year"]
        h.source = "spec-sheet"
        h.notes.append(f"matched '{spec['name']}', sockets assumed {chips}")
    else:
        h.notes.append(f"CPU '{model_name}' not found in the spec sheets")
        if "implementer" in model_name:
            h.notes.append("ARM host: describe it in swch-vm-power-hosts (make, chips, cores, threads, tdp, freq_mhz); "
                           "Cloud Energy has few ARM servers, the gateway uses CCF Graviton coefficients meanwhile")
    given = {k: ovr[k] for k in ("make", "chips", "cores", "threads", "tdp", "freq_mhz", "release_year", "ram_gb")
             if ovr.get(k) not in (None, "")}
    if given:
        if spec and "chips" in given and not ({"cores", "threads"} & given.keys()):
            given["cores"], given["threads"] = spec["cores"] * int(given["chips"]), spec["threads"] * int(given["chips"])
        for k, v in given.items():
            setattr(h, k, v if k == "make" else int(v))
        h.source = "spec-sheet+override" if spec else "override"
        h.notes.append(f"override for this node: {given}")
    return h


# --------------------------------------------------------------------------- #
# Model (Cloud Energy, unchanged)                                              #
# --------------------------------------------------------------------------- #
def power_curve(h: Host) -> dict[float, float]:
    """Host wall power (W) at 0..100 % load in 10 % steps, from Cloud Energy's XGBoost model."""
    sys.path.insert(0, str(CE_DIR))
    import pandas as pd
    import xgb                                     # Cloud Energy's module

    xgb.set_silent()
    z = pd.DataFrame.from_dict({
        "HW_CPUFreq": [h.freq_mhz], "CPUThreads": [h.threads], "CPUCores": [h.cores], "TDP": [h.tdp],
        "Hardware_Availability_Year": [h.release_year], "HW_MemAmountGB": [h.ram_gb],
        "CPUMake": [h.make], "FormFactor": [None], "Vendor": [None], "PowerProfile": [None],
        "Turbo": [None], "utilization": [0.0]})
    z = pd.get_dummies(z, columns=["CPUMake", "FormFactor", "Vendor", "PowerProfile"])
    z = z.dropna(axis=1)
    model = xgb.train_model(h.chips, z)
    return {k: float(v) for k, v in xgb.infer_predictions(model, z).items()}


def interp(curve: dict[float, float], pct: float) -> float:
    pct = min(max(pct, 0.0), 100.0)
    lo = min(int(pct // 10) * 10, 90)
    hi = lo + 10
    return curve[float(lo)] + (curve[float(hi)] - curve[float(lo)]) * (pct - lo) / 10.0


# --------------------------------------------------------------------------- #
# Load                                                                         #
# --------------------------------------------------------------------------- #
def cpu_times(proc: Path = PROC) -> tuple[int, int]:
    """(busy, busy+idle) jiffies of the aggregate 'cpu' line; steal and guest are left out
    (guest time is already inside user)."""
    f = (proc / "stat").read_text().splitlines()[0].split()
    v = [int(x) for x in f[1:]] + [0] * 10
    user, nice, system, idle, iowait, irq, softirq = v[:7]
    busy = user + nice + system + irq + softirq
    return busy, busy + idle + iowait


def utilization(prev: tuple[int, int], cur: tuple[int, int]) -> Optional[float]:
    db, dt = cur[0] - prev[0], cur[1] - prev[1]
    return None if dt <= 0 or db < 0 else 100.0 * db / dt


# --------------------------------------------------------------------------- #
# Output                                                                       #
# --------------------------------------------------------------------------- #
def _lbl(d: dict[str, Any]) -> str:
    return ",".join(f'{k}="{str(v).replace(chr(92), chr(92) * 2).replace(chr(34), chr(92) + chr(34))}"'
                    for k, v in d.items() if v not in (None, ""))


def exposition(h: Host, status: str, vcpus: int, ratio: Optional[float],
               util: Optional[float] = None, host_w: Optional[float] = None,
               joules: Optional[float] = None) -> str:
    info = {"status": status, "host_cpu": h.cpu, "host_source": h.source, "make": h.make,
            "chips": h.chips, "cores": h.cores, "threads": h.threads, "tdp": h.tdp,
            "freq_mhz": h.freq_mhz, "release_year": h.release_year, "ram_gb": h.ram_gb,
            "vcpus": vcpus, "vhost_ratio": None if ratio is None else round(ratio, 6),
            "model": "cloud-energy-xgboost", "cloud_energy_commit": CE_COMMIT}
    out = ["# HELP cloud_energy_info Inputs of the Cloud Energy model for this VM.",
           "# TYPE cloud_energy_info gauge", f"cloud_energy_info{{{_lbl(info)}}} 1"]
    if status == "ok" and util is not None and host_w is not None and ratio is not None:
        out += ["# HELP cloud_energy_power_watts Estimated power of this VM (host power x vhost ratio).",
                "# TYPE cloud_energy_power_watts gauge", f"cloud_energy_power_watts {host_w * ratio:.3f}",
                "# HELP cloud_energy_host_power_watts Estimated power of the whole host at the same load.",
                "# TYPE cloud_energy_host_power_watts gauge", f"cloud_energy_host_power_watts {host_w:.3f}",
                "# HELP cloud_energy_cpu_utilization_ratio Load of this VM's vCPUs used for the estimate.",
                "# TYPE cloud_energy_cpu_utilization_ratio gauge",
                f"cloud_energy_cpu_utilization_ratio {util / 100:.4f}",
                "# HELP cloud_energy_vhost_ratio vCPUs of this VM / hardware threads of the host.",
                "# TYPE cloud_energy_vhost_ratio gauge", f"cloud_energy_vhost_ratio {ratio:.6f}",
                "# HELP cloud_energy_joules_total cloud_energy_power_watts integrated since the exporter started.",
                "# TYPE cloud_energy_joules_total counter", f"cloud_energy_joules_total {joules or 0.0:.3f}"]
    return "\n".join(out) + "\n"


def write(text: str, out: Path = OUT) -> None:
    tmp = out.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(out)


def setup() -> tuple[Host, int, Optional[float], Optional[dict[float, float]], str]:
    model_name, vcpus = read_cpuinfo()
    ovr = load_overrides(NODE)
    h = describe_host(model_name, load_sheets(), ovr)
    ratio: Optional[float] = None
    if ovr.get("vhost_ratio"):
        ratio = float(ovr["vhost_ratio"])
    elif h.threads:
        ratio = min(vcpus / h.threads, 1.0)
    if not (h.threads and h.chips and ratio):
        for n in h.notes:
            log.warning(n)
        log.warning("host not identified: set cpu (or chips/cores/threads/tdp/freq_mhz) for node %s in "
                    "ConfigMap swch-vm-power-hosts; no power value is written until then", NODE or "?")
        return h, vcpus, ratio, None, "needs-host-spec"
    for n in h.notes:
        log.info(n)
    log.info("host: %s", asdict(h))
    log.info("vCPUs %d, vhost ratio %.6f; training Cloud Energy model ...", vcpus, ratio)
    curve = power_curve(h)
    log.info("host power curve (W at %% load): %s", {int(k): round(v, 1) for k, v in curve.items()})
    return h, vcpus, ratio, curve, "ok"


def main() -> None:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    h, vcpus, ratio, curve, status = setup()
    if curve is None:
        write(exposition(h, status, vcpus, ratio))
        while True:                       # keep the info series alive; restart the pod after fixing the ConfigMap
            time.sleep(300)
    joules = 0.0
    prev, t_prev = cpu_times(), time.monotonic()
    while True:
        time.sleep(INTERVAL)
        cur, t_cur = cpu_times(), time.monotonic()
        util = utilization(prev, cur)
        if util is not None:
            host_w = interp(curve, util)
            joules += host_w * ratio * (t_cur - t_prev)
            write(exposition(h, "ok", vcpus, ratio, util, host_w, joules))
        prev, t_prev = cur, t_cur


if __name__ == "__main__":
    main()
