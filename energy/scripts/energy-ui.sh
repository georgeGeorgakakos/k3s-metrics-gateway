#!/bin/sh
# energy-ui.sh - the energy readings as the EMS sidecar sees them (swch-metrics-ui API, host B).
#
#     UI=http://193.225.251.34/swch-metrics-ui UI_PASSWORD=... sh energy-ui.sh
#     UI=http://127.0.0.1:8090 sh energy-ui.sh          # after: kubectl -n <ems-ns> port-forward deploy/emsserver-ems-server 8090
#
# Calls (all read-only except "run", which polls the collectors once now):
#   POST /api/collectors/energy-native/run      poll the gateway(s) now
#   GET  /api/samples?collector=energy-native   latest samples, as sent to EMS (STOMP /topic/swch_k3s_*)
#   GET  /api/metrics                           metric names the client knows -> energy ones listed
#   GET  /api/series?metric=...                 the time series the UI charts
set -u
UI="${UI:?set UI, e.g. http://<ems-host>/swch-metrics-ui}"
UI="${UI%/}"
USER_="${UI_USER:-admin}"
AUTH=""
[ -n "${UI_PASSWORD:-}" ] && AUTH="-u $USER_:$UI_PASSWORD"
get() { curl -s --max-time 30 $AUTH "$UI$1"; }
post() { curl -s --max-time 60 $AUTH -X POST "$UI$1"; }
pretty() { if command -v jq >/dev/null 2>&1; then jq "$@"; else cat; fi; }
h() { printf '\n== %s ==\n' "$1"; }

h "Energy collectors configured in the sidecar"
get /api/config | pretty -c '.config.collectors[]? | select(.type=="energy") | {id, enabled: (.enabled // true), interval, params}'

for c in energy-native energy-plugs energy-estimates energy-netdata; do
  h "POST /api/collectors/$c/run"
  post "/api/collectors/$c/run" | pretty -c '{collector, count, detail}'
done

h "GET /api/samples?collector=energy-native  (what EMS receives)"
get "/api/samples?collector=energy-native&limit=50" | pretty -c '.[] | {metric, value, node: .labels.node, unit: .labels.unit, quality: .labels.quality}'

h "GET /api/samples?collector=energy-plugs"
get "/api/samples?collector=energy-plugs&limit=20" | pretty -c '.[] | {metric, value, node: .labels.node, plug: .labels.plug}'

h "GET /api/samples?collector=energy-estimates  (derived layer)"
get "/api/samples?collector=energy-estimates&limit=20" | pretty -c '.[] | {metric, value, node: .labels.node, method: .labels.method}'

h "GET /api/samples?collector=energy-netdata  (Netdata agents per node)"
get "/api/samples?collector=energy-netdata&limit=30" | pretty -c '.[] | {metric, value, node: .labels.node, via: .labels.via, version: .labels.version}'

h "Energy metric names known to the UI"
get /api/metrics | pretty -r '.[] | select(.metric | test("rapl|pmic|hwmon|ipmi|nvidia_smi_power|smartplug|energy_|netdata_")) | "\(.metric)  \(.instances | join(", "))"'

h "GET /api/series?metric=swch_k3s_node_rapl_package_joules_total  (chart data)"
get "/api/series?metric=swch_k3s_node_rapl_package_joules_total" | pretty -c '.[] | {instance, last: .points[-1]}'
