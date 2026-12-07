#!/usr/bin/env bash
# deploy-energy.sh - deploy the whole energy stack of release $VERSION on one k3s cluster, end to end, and check it.
#
# Run on the k3s server (host A or any onboarded cluster), after the gateway runs $VERSION
# (host A: bash upgrade-hostA.sh; new hosts: onboard-k3s-host.sh / make-autoregister-manifest.sh):
#     sudo bash deploy-energy.sh                     # native layer + estimates (CCF) + Cloud Energy on sensorless nodes
#     sudo VM_POWER=off bash deploy-energy.sh        # without swch-vm-power (CCF only on VM nodes)
#     sudo ESTIMATES=off bash deploy-energy.sh       # native layer only
#     sudo HOSTS_FILE=hosts.yaml bash deploy-energy.sh   # also load the host descriptions for swch-vm-power
#     sudo POWERJOULAR=off bash deploy-energy.sh     # no PowerJoular on Raspberry Pi 4 and older
#     sudo NETDATA_INSTALL=yes bash deploy-energy.sh # also install Netdata agents (optional, energy/optional/)
# Netdata agents already running (Helm child pods, or installed on the host) are detected without any option.
#
# Steps (each stops with "✗ ... STOPPED." and the reason when it fails; re-running is safe):
#   1 pre-checks   gateway version and /energy API, images pullable
#   2 native       deploy/k3s/swch-energy.yaml into the k3s auto-deploy folder; wait for NFD, probe, node-exporter
#   3 estimates    ENERGY_DERIVED=true on the gateway (CCF fallback; serves Cloud Energy values)
#   4 vm-power     energy/derived/21-vm-power.yaml (+ ConfigMap from HOSTS_FILE); wait; show what each pod detected
#   5 powerjoular  energy/derived/20-powerjoular.yaml when nodes are labelled energy-board=rpi (Pi 4 and older)
#   6 check        per node: power source, method and value
set -uo pipefail
VERSION="${VERSION:-0.5.3}"
REF="${REF:-v$VERSION}"                                  # git tag the manifests are taken from
RAW="${RAW:-https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/$REF}"
ESTIMATES="${ESTIMATES:-on}"; VM_POWER="${VM_POWER:-on}"; HOSTS_FILE="${HOSTS_FILE:-}"; POWERJOULAR="${POWERJOULAR:-auto}"
NETDATA_INSTALL="${NETDATA_INSTALL:-no}"
K="${KUBECTL:-k3s kubectl}"; NS=swarm-system; E=swch-energy; D=swch-metrics-gateway
MANIFESTS="${MANIFESTS:-/var/lib/rancher/k3s/server/manifests}"
GW_IMG=ghcr.io/georgegeorgakakos/k3s-metrics-gateway:$VERSION
VMP_IMG=ghcr.io/georgegeorgakakos/swch-vm-power:$VERSION
PJ_IMG=ghcr.io/georgegeorgakakos/powerjoular-sidecar:$VERSION
TMP=$(mktemp -d); PF=""
cleanup() { [ -n "$PF" ] && kill "$PF" 2>/dev/null; rm -rf "$TMP"; }
trap cleanup EXIT INT TERM
die() { echo "  ✗ $1"; echo "STOPPED."; exit 1; }
ok() { echo "  ✓ $1"; }
[ "$(id -u)" = 0 ] || die "run with sudo (writes $MANIFESTS)"

gw() {  # GET on the gateway through a port-forward; API key from the Secret
  if [ -z "$PF" ]; then
    $K -n $NS port-forward svc/$D 18001:8000 >/dev/null 2>&1 & PF=$!; sleep 2
    KEY=$($K -n $NS get secret swch-metrics-gateway-auth -o jsonpath='{.data.API_KEY}' 2>/dev/null | base64 -d 2>/dev/null)
  fi
  curl -s --max-time 30 ${KEY:+-H "X-API-Key: $KEY"} "http://127.0.0.1:18001$1"
}
restart_pf() { [ -n "$PF" ] && kill "$PF" 2>/dev/null; PF=""; sleep 1; }

echo "== 1/6 pre-checks (release $VERSION, manifests from $REF)"
V=$(gw /health | sed -n 's/.*"version":"\([^"]*\)".*/\1/p')
[ -n "$V" ] || die "gateway not reachable in $NS (is swch-metrics-gateway deployed?)"
[ "$V" = "$VERSION" ] && ok "gateway $V" || die "gateway runs '$V', not $VERSION: upgrade it first (host A: bash upgrade-hostA.sh)"
gw /energy/sources | grep -q '^\[' && ok "/energy API present" || die "gateway $V has no /energy API"
curl -fsSL "$RAW/deploy/k3s/swch-energy.yaml" -o "$TMP/swch-energy.yaml" && ok "swch-energy.yaml from $REF" \
  || die "cannot download $RAW/deploy/k3s/swch-energy.yaml (tag $REF pushed?)"
if [ "$VM_POWER" = on ]; then
  curl -fsSL "$RAW/energy/derived/21-vm-power.yaml" -o "$TMP/21-vm-power.yaml" && ok "21-vm-power.yaml from $REF" \
    || die "cannot download 21-vm-power.yaml from $REF"
  crictl pull "$VMP_IMG" >/dev/null 2>&1 || k3s crictl pull "$VMP_IMG" >/dev/null 2>&1 \
    && ok "image $VMP_IMG" || die "cannot pull $VMP_IMG (Release workflow for $REF finished?)"
fi

echo "== 2/6 native layer (namespace $E)"
cp "$TMP/swch-energy.yaml" "$MANIFESTS/swch-energy.yaml" && ok "$MANIFESTS/swch-energy.yaml (k3s applies it)"
for i in $(seq 1 60); do $K get ns $E >/dev/null 2>&1 && break; sleep 2; done
$K get ns $E >/dev/null 2>&1 || die "namespace $E not created by k3s within 2 min (check: $K -n kube-system logs deploy/... or journalctl -u k3s)"
for ds in energy-probe node-exporter; do
  for i in $(seq 1 30); do $K -n $E get ds $ds >/dev/null 2>&1 && break; sleep 2; done
  $K -n $E rollout status ds/$ds --timeout=180s >/dev/null 2>&1 && ok "$ds ready" || die "$ds not ready: $K -n $E get pods -o wide"
done
for i in $(seq 1 30); do
  L=$($K get nodes -o jsonpath='{range .items[*]}{.metadata.name}{"="}{.metadata.labels.feature\.node\.kubernetes\.io/power-source}{" "}{end}')
  echo "$L" | grep -q '=[a-z]' && break; sleep 4
done
echo "$L" | grep -q '=[a-z]' && ok "node labels (power-source): $L" \
  || die "no power-source labels after 2 min: NFD running? $K -n $E get pods"
if [ "$NETDATA_INSTALL" = yes ]; then
  curl -fsSL "$RAW/energy/optional/netdata-helmchart.yaml" -o "$MANIFESTS/netdata-helmchart.yaml" \
    && ok "Netdata HelmChart in $MANIFESTS (children on every node, port 19999)" || die "cannot download netdata-helmchart.yaml from $REF"
  for i in $(seq 1 90); do $K -n netdata get ds -l app=netdata,role=child -o name 2>/dev/null | grep -q . && break; sleep 2; done
  D=$($K -n netdata get ds -l app=netdata,role=child -o name 2>/dev/null | head -1)
  [ -n "$D" ] && $K -n netdata rollout status "$D" --timeout=300s >/dev/null && ok "Netdata children ready" \
    || echo "  ! Netdata children not ready yet: $K -n netdata get pods (the summary below may not list them)"
fi
gw "/energy/netdata?refresh=true" > "$TMP/nd.json"
python3 - "$TMP/nd.json" <<'PY' 2>/dev/null || true
import json, sys
d = json.load(open(sys.argv[1]))
a = d.get("agents") or []
parts = []
for x in a:
    use = "used" if x.get("used_as_native_source") else "not used: node has another native source"
    parts.append("%s (%s, %s power series, %s)" % (x["node"], x["via"], x.get("power_series"), use))
print("  - Netdata (mode %s): %s" % (d.get("mode"), ", ".join(parts) if parts else "none found"))
PY

echo "== 3/6 estimates"
if [ "$ESTIMATES" = on ]; then
  CUR=$($K -n $NS get deploy $D -o jsonpath='{.spec.template.spec.containers[?(@.name=="gateway")].env[?(@.name=="ENERGY_DERIVED")].value}')
  if [ "$CUR" = true ]; then ok "ENERGY_DERIVED already true"
  else
    $K -n $NS set env deploy/$D -c gateway ENERGY_DERIVED=true >/dev/null || die "set env failed"
    $K -n $NS rollout status deploy/$D --timeout=180s >/dev/null || die "gateway rollout failed"
    restart_pf; ok "ENERGY_DERIVED=true (gateway restarted)"
  fi
else
  echo "  - skipped (ESTIMATES=$ESTIMATES)"
fi

echo "== 4/6 Cloud Energy on nodes without a sensor (swch-vm-power)"
if [ "$VM_POWER" = on ] && [ "$ESTIMATES" = on ]; then
  sed -i "s#ghcr.io/georgegeorgakakos/swch-vm-power:[0-9.]*#$VMP_IMG#" "$TMP/21-vm-power.yaml"
  $K apply -f "$TMP/21-vm-power.yaml" >/dev/null || die "apply 21-vm-power.yaml failed"
  if [ -n "$HOSTS_FILE" ]; then
    [ -f "$HOSTS_FILE" ] || die "HOSTS_FILE $HOSTS_FILE not found"
    $K -n $E create configmap swch-vm-power-hosts --from-file=hosts.yaml="$HOSTS_FILE" --dry-run=client -o yaml | $K apply -f - >/dev/null \
      && ok "host descriptions from $HOSTS_FILE" || die "ConfigMap from $HOSTS_FILE failed"
    $K -n $E rollout restart ds/swch-vm-power >/dev/null
  fi
  N=$($K -n $E get ds swch-vm-power -o jsonpath='{.status.desiredNumberScheduled}')
  if [ "${N:-0}" = 0 ]; then
    ok "swch-vm-power applied; 0 nodes need it (every node has a sensor or is a Pi/Jetson)"
  else
    $K -n $E rollout status ds/swch-vm-power --timeout=300s >/dev/null && ok "swch-vm-power ready on $N node(s)" \
      || die "swch-vm-power not ready: $K -n $E describe ds swch-vm-power"
    sleep 25   # model training (seconds) + first 10 s sample
    for p in $($K -n $E get pods -l app.kubernetes.io/name=swch-vm-power -o jsonpath='{.items[*].metadata.name}'); do
      n=$($K -n $E get pod "$p" -o jsonpath='{.spec.nodeName}')
      echo "  -- $n ($p)"
      $K -n $E logs "$p" 2>/dev/null | grep -E "matched|not found|override|host:|vhost ratio|power curve|not identified" | sed 's/^/     /' | head -8
    done
  fi
else
  echo "  - skipped (VM_POWER=$VM_POWER, ESTIMATES=$ESTIMATES)"
fi

echo "== 5/6 PowerJoular on Raspberry Pi 4 and older"
PIS=$($K get nodes -l feature.node.kubernetes.io/energy-board=rpi -o jsonpath='{.items[*].metadata.name}')
if [ "$POWERJOULAR" = off ] || [ "$ESTIMATES" != on ]; then
  echo "  - skipped (POWERJOULAR=$POWERJOULAR, ESTIMATES=$ESTIMATES)"
elif [ -z "$PIS" ]; then
  echo "  - no node labelled energy-board=rpi"
else
  curl -fsSL "$RAW/energy/derived/20-powerjoular.yaml" -o "$TMP/20-powerjoular.yaml" || die "cannot download 20-powerjoular.yaml from $REF"
  sed -i "s#ghcr.io/georgegeorgakakos/powerjoular-sidecar:[0-9.]*#$PJ_IMG#" "$TMP/20-powerjoular.yaml"
  $K apply -f "$TMP/20-powerjoular.yaml" >/dev/null || die "apply 20-powerjoular.yaml failed"
  $K -n $E rollout status ds/powerjoular --timeout=300s >/dev/null && ok "powerjoular ready on: $PIS" \
    || die "powerjoular not ready (arm64 OS on the Pi? image $PJ_IMG pulled?): $K -n $E describe ds powerjoular"
  sleep 15
fi

echo "== 6/6 result per node"
gw /energy/sources > "$TMP/src.json"; gw /energy/estimates > "$TMP/est.json"
python3 - "$TMP/src.json" "$TMP/est.json" <<'PY'
import json, sys
src = json.load(open(sys.argv[1]))
try:
    est = json.load(open(sys.argv[2]))
except Exception:
    est = {}
by = {}
for s in est.get("samples", []) if isinstance(est, dict) else []:
    by.setdefault(s["node"], []).append(s)
for n in src:
    node = n.get("node") or n.get("name")
    nat = n.get("native_sources") or []
    if nat:
        print(f"  ✓ {node}: measured ({', '.join(map(str, nat))})")
        continue
    ss = by.get(node, [])
    ce = [s for s in ss if s["name"] == "cloud_energy_power_watts"]
    pj = [s for s in ss if s["name"] == "powerjoular_total_power_watts"]
    info = [s for s in ss if s["name"] == "cloud_energy_info"]
    ccf = [s for s in ss if s.get("method") == "ccf-linear"]
    if pj:
        print(f"  ✓ {node}: estimated, powerjoular = {pj[0]['value']:.3f} W ({n.get('board')})")
    elif n.get("board") == "rpi":
        print(f"  - {node}: Raspberry Pi without sensor; no PowerJoular value yet (pod running? a smart plug gives a measured value)")
    elif ce:
        h = info[0]["labels"].get("host_cpu", "?") if info else "?"
        print(f"  ✓ {node}: estimated, cloud-energy-xgboost = {ce[0]['value']:.3f} W (host {h})")
    elif ccf:
        why = info[0]["labels"].get("status") if info else "swch-vm-power not on this node"
        coeff = ccf[0].get("labels", {}).get("coefficients", "")
        print(f"  ✓ {node}: estimated, ccf-linear = {ccf[0]['value']:.3f} W ({why}; coefficients {coeff})")
        if why == "needs-host-spec":
            print(f"      describe the host of {node} in ConfigMap swch-vm-power-hosts to get Cloud Energy (docs/energy-estimates.md)")
    elif not est or (isinstance(est, dict) and (est.get("enabled") is False or "detail" in est)):
        print(f"  - {node}: no sensor; estimates are off")
    else:
        print(f"  - {node}: no sensor; no estimate yet (metrics-server usage missing? wait 1 min and run energy-cluster.sh)")
PY
echo
echo "Next: on host B enable the estimates collector: ENERGY_ESTIMATES=on bash upgrade-hostB.sh (or UI → Collectors → energy-estimates)."
echo "Full view of this cluster: sudo sh energy-cluster.sh"
