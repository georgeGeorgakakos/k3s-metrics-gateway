# deploy: which file goes where

Start here. One table per host: the files to copy from this repository, the files that are **generated on the
host** (they hold keys, so they are never in git), and the command to run. Full step-by-step guide with diagrams:
[docs/add-k3s-host.md](../docs/add-k3s-host.md).

```mermaid
flowchart LR
  subgraph B["Host B · EMS · 193.225.251.34"]
    B1["upgrade-hostB.sh"] --> B2[["REGISTRATION_TOKEN<br/>(Secret)"]]
    B3["make-autoregister-manifest.sh"] --> B4[["swch-metrics-gateway-autoregister.yaml<br/>(generated, stays on host B)"]]
  end
  subgraph A["Host A · k3s + OptimusDB · 193.225.250.240"]
    A1["upgrade-hostA.sh &lt;token&gt;"]
  end
  subgraph N["New k3s host (C, D, …)"]
    N1["/var/lib/rancher/k3s/server/manifests/<br/>swch-metrics-gateway-autoregister.yaml"]
  end
  B2 -. "token" .-> A1
  B4 -- "scp / cloud-init" --> N1
```

Working folder on hosts A and B: **`/opt/iccs/Scripts/SetupK3sMetric`**.

## Host B: EMS (`193.225.251.34`)

| File | From | Purpose |
|------|------|---------|
| [`hosts/hostB/upgrade-hostB.sh`](hosts/hostB/upgrade-hostB.sh) | repo | installs or upgrades the EMS sidecar, creates the registration token, enables the trust sink |
| [`hosts/hostB/hostB-ems-sidecar-patch.yaml`](hosts/hostB/hostB-ems-sidecar-patch.yaml) | repo | sidecar patch used by `upgrade-hostB.sh` |
| [`hosts/hostB/check-trust.sh`](hosts/hostB/check-trust.sh) | repo | trust evidence: sidecar vs OptimusDB |
| [`onboard/make-autoregister-manifest.sh`](onboard/make-autoregister-manifest.sh) | repo | builds the zero-touch file for new hosts |
| [`onboard/e2e-check.sh`](onboard/e2e-check.sh) | repo | end-to-end check of one cluster (UI → EMS broker → OptimusDB) |
| [`onboard/kbtrust-query.sh`](onboard/kbtrust-query.sh) | repo | reads the trust records from OptimusDB |
| [`onboard/kbtrust-filter-test.sh`](onboard/kbtrust-filter-test.sh) | repo | shows which OptimusDB filters work (nested paths, operators) |
| `hostB-ems.yaml` | **generated** (existing) | sidecar resources with the API key and UI password |
| `swch-metrics-gateway-autoregister.yaml` | **generated** by `make-autoregister-manifest.sh` | one file for every new host: token, fleet API key, gateway (mode 600) |
| `fleet-api-key` | **generated** by `make-autoregister-manifest.sh` | API key shared by the auto-registered gateways |

```bash
cd /opt/iccs/Scripts/SetupK3sMetric
B=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/main/deploy
for f in hosts/hostB/upgrade-hostB.sh hosts/hostB/hostB-ems-sidecar-patch.yaml hosts/hostB/check-trust.sh \
         onboard/make-autoregister-manifest.sh onboard/e2e-check.sh onboard/kbtrust-query.sh onboard/kbtrust-filter-test.sh; do
  sudo curl -fsSL "$B/$f" -o "$(basename "$f")"; done
sudo chmod +x *.sh

TRUST_NS=optimusddc bash upgrade-hostB.sh       # 1. once / on upgrade: prints the REGISTRATION TOKEN
bash make-autoregister-manifest.sh              # 2. once: swch-metrics-gateway-autoregister.yaml for new hosts
bash e2e-check.sh epm-server                    # 3. any time: end-to-end check of one cluster
```

## Host A: k3s + OptimusDB (`193.225.250.240`, cluster `epm-server`)

| File | From | Purpose |
|------|------|---------|
| [`hosts/hostA/upgrade-hostA.sh`](hosts/hostA/upgrade-hostA.sh) | repo | upgrades the gateway and registers it with host B |
| `hostA-gateway.yaml` | **generated** (existing) | gateway with the API key |

```bash
cd /opt/iccs/Scripts/SetupK3sMetric
sudo curl -fsSL https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/main/deploy/hosts/hostA/upgrade-hostA.sh -o upgrade-hostA.sh
bash upgrade-hostA.sh                              # upgrade: token read from this cluster's Secret
bash upgrade-hostA.sh <registration token from host B>   # first install (or a new token)
HOSTB_SSH=ubuntu@193.225.251.34 bash upgrade-hostA.sh    # first install, token read from host B over SSH
```

The token is looked up in this order: argument, `$REGISTRATION_TOKEN`, Secret
`swarm-system/swch-metrics-gateway-auth` on host A, host B over SSH (`HOSTB_SSH`, needs key login and
passwordless `sudo` there). New hosts need no token at all: apply the manifest made by
`make-autoregister-manifest.sh` on host B (below).

### Energy metrics on host A (or any k3s host)

| File | From | Purpose |
|------|------|---------|
| [`k3s/swch-energy.yaml`](k3s/swch-energy.yaml) | repo (`make energy-manifest`) | energy exporters per node type ([energy/README.md](../energy/README.md)) |

```bash
sudo curl -fsSL https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/main/deploy/k3s/swch-energy.yaml \
  -o /var/lib/rancher/k3s/server/manifests/swch-energy.yaml          # k3s applies it on its own
sudo curl -fsSL https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/main/energy/scripts/energy-cluster.sh -o energy-cluster.sh
sh energy-cluster.sh                                                  # labels, exporters, /energy/* readings
```

The `/energy/*` endpoints need gateway and sidecar 0.4.0 or newer.

**All in one (0.5.0):** `sudo bash deploy-energy.sh` deploys the native layer, the estimates and Cloud Energy
(swch-vm-power) and prints the method and value per node. Step-by-step guide: [docs/deploy-energy-0.5.0.md](../docs/deploy-energy-0.5.0.md).

## New k3s host (host C, D, …)

**Zero-touch** (recommended): only one file, copied from host B. Nothing to download from GitHub.

```bash
# on host B
scp /opt/iccs/Scripts/SetupK3sMetric/swch-metrics-gateway-autoregister.yaml <user>@<new-host>:/tmp/
# on the new host
sudo install -m 600 /tmp/swch-metrics-gateway-autoregister.yaml /var/lib/rancher/k3s/server/manifests/
rm /tmp/swch-metrics-gateway-autoregister.yaml
# on host B, about a minute later
bash e2e-check.sh <hostname of the new host>
```

For new VMs, put the same file in the user-data with [`onboard/cloud-init-k3s-swch.yaml`](onboard/cloud-init-k3s-swch.yaml).

**One command** (custom cluster name or URL): [`onboard/onboard-k3s-host.sh`](onboard/onboard-k3s-host.sh).

```bash
curl -fsSL https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/main/deploy/onboard/onboard-k3s-host.sh -o onboard-k3s-host.sh
sudo REGISTER_URL=http://193.225.251.34/swch-metrics-ui/api/register REGISTER_TOKEN=<token> \
     CLUSTER_NAME=<unique-name> SWARM_ID=swarm-01 bash onboard-k3s-host.sh
```

## Any host: read the trust records

```bash
curl -fsSLO https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/main/deploy/onboard/kbtrust-query.sh
chmod +x kbtrust-query.sh && ./kbtrust-query.sh cluster=epm-server
```

See [docs/query-kbtrust.md](../docs/query-kbtrust.md).

## Folders

| Folder | Content |
|--------|---------|
| [`hosts/`](hosts/) | scripts for the two existing hosts A and B |
| [`onboard/`](onboard/) | scripts for adding k3s hosts and for checking the whole chain |
| [`k3s/`](k3s/) | gateway manifests (generated by `scripts/render_manifest.py`): `swch-metrics-gateway.yaml` (single cluster), `swch-metrics-gateway-onboard.yaml` (template used by the onboarding scripts); `swch-energy.yaml` (energy exporters, generated by `scripts/bundle_energy.py`) |
| [`ems/`](ems/) | manual EMS sidecar patch (generated) |
| [`examples/`](examples/) | client configurations and the cluster-builder example |

**Versions.** Scripts are taken from `main`. The image version they install is set by `VERSION` (default `0.5.0`);
run `VERSION=<x.y.z> bash <script>` for another release.

**Generated files** (`host*-*.yaml`, `swch-metrics-gateway-autoregister.yaml`, `fleet-api-key`) contain keys.
They stay on the hosts and are excluded by `.gitignore`; never upload them through the GitHub web page.
