#!/bin/sh
# energy-host.sh - print every native power / energy reading of THIS host, unchanged.
#
# Run on any node of the k3s cluster (edge board, bare-metal server, VM):
#     sudo sh energy-host.sh            # everything
#     sudo sh energy-host.sh hw         # only the hardware readings (no Kubernetes)
#     sudo sh energy-host.sh k3s        # only what the k3s energy stack exposes on this host
#
# Values are printed exactly as the kernel or vendor tool reports them, in their native units
# (RAPL: microjoules; hwmon: millivolts / milliamps / microwatts; vcgencmd: V / A; nvidia-smi: W;
# IPMI DCMI: W). Nothing is converted or computed.
set -u
WHAT="${1:-all}"
TEXTFILE="${TEXTFILE:-/var/lib/swch-energy/textfile}"
FEATURES="${FEATURES:-/etc/kubernetes/node-feature-discovery/features.d/energy}"
KUBECTL="${KUBECTL:-kubectl}"
command -v "$KUBECTL" >/dev/null 2>&1 || KUBECTL="k3s kubectl"

h() { printf '\n== %s ==\n' "$1"; }
have() { command -v "$1" >/dev/null 2>&1; }

hw() {
  h "Host"
  echo "hostname: $(hostname)"
  [ -r /sys/firmware/devicetree/base/model ] && echo "board: $(tr -d '\000' < /sys/firmware/devicetree/base/model)"
  grep -q hypervisor /proc/cpuinfo 2>/dev/null && echo "cpu flags: hypervisor (this is a VM: no RAPL, no BMC)"

  h "RAPL energy counters (Intel / AMD) - energy_uj, microjoules, cumulative"
  found=0
  for z in /sys/class/powercap/intel-rapl:*; do
    [ -d "$z" ] || continue
    found=1
    printf '%-32s name=%-8s energy_uj=%s max_energy_range_uj=%s\n' "$(basename "$z")" \
      "$(cat "$z/name" 2>/dev/null)" "$(cat "$z/energy_uj" 2>/dev/null || echo 'n/a (run as root)')" \
      "$(cat "$z/max_energy_range_uj" 2>/dev/null)"
  done
  [ "$found" = 1 ] || echo "none (no /sys/class/powercap/intel-rapl:* - ARM board or VM)"

  h "hwmon power / voltage / current sensors - power µW, in mV, curr mA"
  found=0
  for d in /sys/class/hwmon/hwmon*; do
    [ -d "$d" ] || continue
    files=$(ls "$d" 2>/dev/null | grep -E '^(power[0-9]+_(input|average)|in[0-9]+_input|curr[0-9]+_input)$')
    [ -n "$files" ] || continue
    found=1
    echo "$(basename "$d") chip=$(cat "$d/name" 2>/dev/null)"
    for f in $files; do
      lbl=$(cat "$d/${f%_*}_label" 2>/dev/null || true)
      printf '  %-18s %-14s %s\n' "$f" "${lbl:-}" "$(cat "$d/$f" 2>/dev/null)"
    done
  done
  [ "$found" = 1 ] || echo "none"

  h "Raspberry Pi 5 PMIC - vcgencmd pmic_read_adc (V / A per rail)"
  if have vcgencmd; then vcgencmd pmic_read_adc 2>&1 || true; else echo "vcgencmd not installed (not a Raspberry Pi OS host)"; fi

  h "NVIDIA GPU - nvidia-smi power.draw (W)"
  if have nvidia-smi; then
    nvidia-smi --query-gpu=index,name,power.draw,power.limit --format=csv 2>&1 || true
  else echo "nvidia-smi not installed"; fi

  h "BMC - IPMI DCMI power reading (W)"
  if [ -e /dev/ipmi0 ]; then
    if have ipmitool; then ipmitool dcmi power reading 2>&1 || true
    elif have ipmi-dcmi; then ipmi-dcmi --get-system-power-statistics 2>&1 || true
    else echo "/dev/ipmi0 present; install ipmitool or freeipmi to read it"; fi
  else echo "no /dev/ipmi0 (no BMC, or ipmi_devintf not loaded)"; fi

  h "Netdata agent on this host (port ${NETDATA_PORT:-19999}) - power / energy charts, as Netdata reports them"
  NDP="${NETDATA_PORT:-19999}"
  if curl -s --max-time 3 "http://127.0.0.1:$NDP/api/v1/info" | grep -q '"version"'; then
    echo "Netdata $(curl -s --max-time 3 "http://127.0.0.1:$NDP/api/v1/info" | sed -n 's/.*"version" *: *"\([^"]*\)".*/\1/p' | head -1) answers on :$NDP"
    NDF=$(mktemp)
    curl -s --max-time 10 "http://127.0.0.1:$NDP/api/v1/allmetrics?format=json" > "$NDF"
    python3 - "$NDF" <<'PY' || echo "  (could not read allmetrics)"
import json, re, sys
units = {"w", "watts", "mw", "milliwatts", "kw", "kilowatts", "j", "joules", "kj", "kilojoules",
         "wh", "watt-hours", "kwh", "kilowatt-hours"}
n = 0
for cid, ch in (json.load(open(sys.argv[1])) or {}).items():
    u = str(ch.get("units", ""))
    if re.sub(r"\s+", "", u.lower()) in units:
        ctx = ch.get("context", cid)
        for d in (ch.get("dimensions") or {}).values():
            print(ctx, cid, d.get("name"), "=", d.get("value"), u)
            n += 1
print("(%d power/energy series)" % n if n else "(no power/energy charts: no RAPL/IPMI/GPU/sensor data reached Netdata)")
PY
    rm -f "$NDF"
  else
    echo "no Netdata agent on :$NDP"
  fi
}

k3s() {
  h "Labels the energy-probe wrote for this host ($FEATURES)"
  cat "$FEATURES" 2>/dev/null || echo "not present - energy-probe not running here yet"

  h "Textfile metrics on this host ($TEXTFILE)"
  for f in "$TEXTFILE"/*.prom; do [ -r "$f" ] && { echo "# $f"; grep -v '^#' "$f"; }; done 2>/dev/null
  ls "$TEXTFILE"/*.prom >/dev/null 2>&1 || echo "none"

  node=$(hostname)
  h "Energy exporters scheduled on node $node"
  $KUBECTL -n swch-energy get pods -o wide --field-selector "spec.nodeName=$node" 2>&1 || true

  h "Native metrics straight from the exporters on this host (pod IPs are reachable from the node)"
  $KUBECTL -n swch-energy get pods -l swarmchestrate.eu/energy-exporter=true \
    --field-selector "spec.nodeName=$node,status.phase=Running" \
    -o jsonpath='{range .items[*]}{.metadata.name} {.status.podIP} {.metadata.annotations.swarmchestrate\.eu/energy-port}{"\n"}{end}' 2>/dev/null |
  while read -r name ip port; do
    [ -n "$ip" ] || continue
    echo "# $name  http://$ip:$port/metrics"
    curl -s --max-time 5 "http://$ip:$port/metrics" |
      grep -E '^(node_rapl_|node_hwmon_(power|in_volts|curr_amps)|pi_pmic_rail_|ipmi_dcmi_power|ipmi_power_watts|nvidia_smi_power_draw|energy_power_source_info|powerjoular_|pipower_)' || echo "  (no energy series)"
  done
}

case "$WHAT" in
  hw) hw ;;
  k3s) k3s ;;
  *) hw; k3s ;;
esac
