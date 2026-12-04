#!/bin/sh
# energy-cluster.sh - every energy reading of the cluster, through the k3s Metrics Gateway.
#
# Run where kubectl reaches the cluster (e.g. on the k3s server, host A):
#     sh energy-cluster.sh                 # sources, native metrics, plugs, estimates
#     sh energy-cluster.sh metrics         # native metrics only, Prometheus text
#     sh energy-cluster.sh node <name>     # native metrics of one node
#     GATEWAY=http://<host>/swch-metrics sh energy-cluster.sh   # use an exposed gateway instead
#
# The gateway API key (if any) is read from the swch-metrics-gateway-auth Secret.
set -u
NS="${GATEWAY_NAMESPACE:-swarm-system}"
KUBECTL="${KUBECTL:-kubectl}"
command -v "$KUBECTL" >/dev/null 2>&1 || KUBECTL="k3s kubectl"
WHAT="${1:-all}"
PF_PID=""

cleanup() { [ -n "$PF_PID" ] && kill "$PF_PID" 2>/dev/null; }
trap cleanup EXIT INT TERM

if [ -z "${GATEWAY:-}" ]; then
  $KUBECTL -n "$NS" port-forward svc/swch-metrics-gateway 18000:8000 >/dev/null 2>&1 &
  PF_PID=$!
  GATEWAY=http://127.0.0.1:18000
  sleep 2
fi
KEY="${API_KEY:-$($KUBECTL -n "$NS" get secret swch-metrics-gateway-auth -o jsonpath='{.data.API_KEY}' 2>/dev/null | base64 -d 2>/dev/null)}"
get() { curl -s --max-time 30 ${KEY:+-H "X-API-Key: $KEY"} "$GATEWAY$1"; }
pretty() { if command -v jq >/dev/null 2>&1; then jq "$@"; else cat; fi; }
h() { printf '\n== %s ==\n' "$1"; }

# the /energy endpoints exist from gateway 0.4.0 on
VER=$(get /health | sed -n 's/.*"version":"\([^"]*\)".*/\1/p')
if ! get /energy/sources | grep -q '^\['; then
  echo "Gateway at $GATEWAY answers version '${VER:-?}' without the /energy endpoints."
  echo "Upgrade it to 0.4.0 or newer (host A: bash upgrade-hostA.sh <token>), then run this again."
  exit 1
fi
echo "gateway version $VER"

case "$WHAT" in
  metrics) get "/energy/metrics?format=prometheus"; exit ;;
  node) get "/energy/metrics?format=prometheus&node=${2:?node name}"; exit ;;
esac

h "Node labels set by the energy-probe"
$KUBECTL get nodes -L feature.node.kubernetes.io/power-source,feature.node.kubernetes.io/energy-board,feature.node.kubernetes.io/energy-gpu,feature.node.kubernetes.io/energy-bmc

h "Energy exporters"
$KUBECTL -n swch-energy get ds,pods -o wide

h "GET /energy/sources  (what each node can measure natively)"
get /energy/sources | pretty -c '.[] | {node, power_source, board, gpu, bmc, native_sources, exporters, netdata: (.netdata.via // null)}'

h "GET /energy/netdata  (Netdata agents found, and whether they are used as a native source)"
get /energy/netdata | pretty -c '{mode, agents: [.agents[]? | {node, via, version, power_series, used_as_native_source, error}]}'

h "GET /energy/metrics?format=prometheus  (native readings, unchanged)"
get "/energy/metrics?format=prometheus"

h "GET /energy/metrics  (errors only)"
get /energy/metrics | pretty -c '{exporters, errors}'

h "GET /energy/plugs?format=prometheus  (smart plugs)"
get "/energy/plugs?format=prometheus"

h "GET /energy/estimates  (derived layer: only if ENERGY_DERIVED=true on the gateway)"
get /energy/estimates | pretty -c '.samples[]? // .'
