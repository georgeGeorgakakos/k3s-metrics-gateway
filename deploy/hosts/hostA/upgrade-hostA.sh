#!/usr/bin/env bash
# Host A (k3s + OptimusDB, 193.225.250.240): upgrade the gateway to v0.5.2 (energy endpoints, Cloud Energy estimates) and let it register
# itself with the EMS sidecar on host B. Keeps the API key as it is.
# Run in /opt/iccs/Scripts/SetupK3sMetric:   bash upgrade-hostA.sh [registration-token-from-host-B]
# The token is taken from, in this order: the argument, $REGISTRATION_TOKEN, this cluster's Secret
# swarm-system/swch-metrics-gateway-auth (set by an earlier run), or host B over SSH when HOSTB_SSH=user@host is set.
# ENERGY_DERIVED=true (default) enables /energy/estimates (Cloud Energy / CCF for nodes without a power sensor), which
# the energy-estimates collector on host B reads; ENERGY_DERIVED=false keeps native readings only.
set -uo pipefail
DIR="$(cd "$(dirname "$0")" && pwd)"; K="sudo k3s kubectl"; NS=swarm-system; D=swch-metrics-gateway
VERSION="${VERSION:-0.5.2}"
IMG=ghcr.io/georgegeorgakakos/k3s-metrics-gateway:$VERSION
TOKEN="${1:-${REGISTRATION_TOKEN:-}}"; TOKEN_FROM="argument/env"
HOSTB_SSH="${HOSTB_SSH:-}"
ENERGY_DERIVED="${ENERGY_DERIVED:-true}"
case "$ENERGY_DERIVED" in true|false) ;; *) echo "  ✗ ENERGY_DERIVED must be true or false"; exit 1 ;; esac
REGISTER_URL="${REGISTER_URL:-http://193.225.251.34/swch-metrics-ui/api/register}"
PUBLIC_URL="${PUBLIC_URL:-http://193.225.250.240/swch-metrics}"
KEY=$(grep ' API_KEY:' "$DIR/hostA-gateway.yaml" 2>/dev/null | awk '{print $2}')
G=http://localhost/swch-metrics
die() { echo "  ✗ $1"; echo "STOPPED."; exit 1; }
if [ -z "$TOKEN" ]; then
  TOKEN="$($K -n $NS get secret swch-metrics-gateway-auth -o jsonpath='{.data.REGISTRATION_TOKEN}' 2>/dev/null | base64 -d 2>/dev/null || true)"
  TOKEN_FROM="secret $NS/swch-metrics-gateway-auth (earlier run)"
fi
if [ -z "$TOKEN" ] && [ -n "$HOSTB_SSH" ]; then
  TOKEN="$(ssh -o BatchMode=yes -o ConnectTimeout=10 "$HOSTB_SSH" \
    "sudo -n k3s kubectl -n default get secret swch-metrics-gateway-auth -o jsonpath='{.data.REGISTRATION_TOKEN}'" 2>/dev/null | base64 -d 2>/dev/null || true)"
  TOKEN_FROM="host B over SSH ($HOSTB_SSH)"
fi
[ -n "$TOKEN" ] || die "no registration token: pass it (bash upgrade-hostA.sh <token>), or set HOSTB_SSH=user@193.225.251.34 to read it from host B"
echo "  ✓ registration token from $TOKEN_FROM"

echo "== 1/4 pre-checks"
sudo k3s crictl pull "$IMG" >/dev/null 2>&1 && echo "  ✓ image $IMG" || die "cannot pull $IMG"
c=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$REGISTER_URL"); [ "$c" = 405 ] \
  && echo "  ✓ EMS sidecar (v0.3+) reachable: $REGISTER_URL" || die "$REGISTER_URL answered $c (expected 405: run upgrade-hostB.sh first)"
mkdir -p "$DIR/backup"; $K -n $NS get deploy $D -o yaml > "$DIR/backup/gateway-deploy-$(date +%Y%m%d-%H%M%S).yaml"

echo "== 2/4 token + registration settings"
$K -n $NS patch secret swch-metrics-gateway-auth --type merge -p "{\"stringData\":{\"REGISTRATION_TOKEN\":\"$TOKEN\"}}" >/dev/null || die "secret patch failed"
$K -n $NS patch deployment $D --type strategic -p "{\"spec\":{\"template\":{\"spec\":{\"containers\":[{\"name\":\"gateway\",\"image\":\"$IMG\",\"env\":[
  {\"name\":\"REGISTER_URL\",\"value\":\"$REGISTER_URL\"},{\"name\":\"PUBLIC_URL\",\"value\":\"$PUBLIC_URL\"},
  {\"name\":\"REGISTER_INTERVAL\",\"value\":\"300\"},{\"name\":\"ENERGY_DERIVED\",\"value\":\"$ENERGY_DERIVED\"},
  {\"name\":\"REGISTER_TOKEN\",\"valueFrom\":{\"secretKeyRef\":{\"name\":\"swch-metrics-gateway-auth\",\"key\":\"REGISTRATION_TOKEN\",\"optional\":true}}}]}]}}}}" >/dev/null \
  || die "deployment patch failed"
echo "  ✓ gateway -> v$VERSION, REGISTER_URL=$REGISTER_URL, PUBLIC_URL=$PUBLIC_URL, ENERGY_DERIVED=$ENERGY_DERIVED"

echo "== 3/4 rollout"
$K -n $NS rollout status deploy/$D --timeout=180s || die "gateway not ready"

echo "== 4/4 registration"
for i in $(seq 1 20); do
  R=$(curl -s -H "X-API-Key: $KEY" "$G/registration"); echo "$R" | grep -q '"status":"registered"' && break; sleep 3
done
echo "$R" | python3 -c "
import sys,json
d=json.load(sys.stdin)
for u,t in d.get('targets',{}).items():
    r=t.get('response') or {}
    print('  ✓' if t['status']=='registered' else '  ✗', u, '->', t['status'], r.get('action',''), 'as', r.get('id',''), t.get('error',''))"
c=$(curl -s -o /dev/null -w '%{http_code}' -H "X-API-Key: $KEY" "$G/energy/estimates")
case "$c" in 200) echo "  ✓ /energy/estimates enabled" ;; 409) echo "  - /energy/estimates disabled (ENERGY_DERIVED=false)" ;;
  *) echo "  ✗ /energy/estimates answered $c" ;; esac
echo
echo "Note: re-applying the old hostA-gateway.yaml would remove the registration settings; re-run this script afterwards."
