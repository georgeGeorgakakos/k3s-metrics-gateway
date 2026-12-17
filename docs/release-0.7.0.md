# Release 0.7.0: push mode for k3s hosts behind NAT

Release 0.7.0 adds **push mode**: a gateway that EMS cannot reach, such as an edge device behind NAT, connects out
to the EMS sidecar and keeps that connection open. EMS reads it over that connection. No port forwarding or VPN is
needed. Details: [push-mode.md](push-mode.md). Everything from 0.6.0 (pipower on Raspberry Pi nodes) is included.

- Gateway: `CONNECT_MODE=push`. It registers as `relay://<cluster>` and keeps a WebSocket open to the sidecar's
  `/api/relay`, authenticated with the registration token. It reconnects by itself.
- Sidecar: accepts `relay://` registrations and the `/api/relay` WebSocket, sends the collectors' requests over
  it, and shows `GET /api/relays`, plus "push" and "connected out" in the Gateways view.
- `onboard-k3s-host.sh`: `MODE=auto|push|pull`. With auto, a host with a private address goes to push.
- Hosts that EMS can reach (host A) stay in pull mode. Nothing changes for them.

## Deploy

1. **Your PC:** commit, push, wait for CI, then tag `v0.7.0` and push the tag. Wait for the Release workflow.
2. **Host B (EMS) first**, because the sidecar must accept push connections:

   ```bash
   cd /opt/iccs/Scripts/SetupK3sMetric
   B=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.7.0
   for f in deploy/hosts/hostB/upgrade-hostB.sh deploy/hosts/hostB/hostB-ems-sidecar-patch.yaml \
            deploy/hosts/hostB/check-trust.sh deploy/onboard/kbtrust-query.sh; do
     sudo curl -fsSL $B/$f -o $(basename $f); done
   ENERGY_ESTIMATES=on bash upgrade-hostB.sh
   ```

   Step 5 lists the push endpoint, `ws://193.225.251.34/swch-metrics-ui/api/relay`.
3. **Host A**, optional and still pull mode: `bash upgrade-hostA.sh` with the v0.7.0 script.
4. **Each edge device** (e.g. the Raspberry Pi 5 `raspberrypi5-3`):

   ```bash
   R=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.7.0
   curl -fsSL $R/deploy/onboard/onboard-k3s-host.sh -o onboard-k3s-host.sh
   sudo REGISTER_URL=http://193.225.251.34/swch-metrics-ui/api/register REGISTER_TOKEN=<token> \
        CLUSTER_NAME=raspberrypi5-3 SWARM_ID=swarm-01 bash onboard-k3s-host.sh
   curl -fsSL $R/energy/scripts/deploy-energy.sh -o deploy-energy.sh && sudo bash deploy-energy.sh
   ```

## Check

- On the device, step 6 of the onboarding ends with `✓ push connection to EMS open`.
- In the EMS UI → Gateways, `raspberrypi5-3` shows `push`, "connected out" and ok.
- In Samples, its `trust_raw` and energy values (`pipower_power_watts`, `pi_pmic_rail_*`) arrive with
  `cluster=raspberrypi5-3`.
