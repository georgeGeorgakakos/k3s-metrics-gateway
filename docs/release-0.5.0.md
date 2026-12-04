# Release 0.5.0: energy for every kind of node

Release 0.4.0 reported energy only where the hardware measures it. Release 0.5.0 adds four things:
- a value for nodes **without** a sensor (cloud VMs, Raspberry Pi 4 and older), always marked as an estimate;
- **Netdata** as an extra measured source;
- support for **devices and ARM**;
- one script, `deploy-energy.sh`, that deploys and checks all of it on a cluster.

Deploy guide: [deploy-energy-0.5.0.md](deploy-energy-0.5.0.md). Overall picture: [energy-e2e.md](energy-e2e.md).

## What you get after the release

| Artifact | Platforms | Used by |
|---|---|---|
| `ghcr.io/georgegeorgakakos/k3s-metrics-gateway:0.5.0` | amd64, arm64 | gateway (every cluster) and EMS sidecar (host B) |
| `ghcr.io/georgegeorgakakos/swch-vm-power:0.5.0` | amd64, arm64 | Cloud Energy model on nodes without a power sensor |
| `ghcr.io/georgegeorgakakos/powerjoular-sidecar:0.5.0` | arm64 | Raspberry Pi 4 and older |
| GitHub release `v0.5.0` | – | rendered gateway manifests, onboarding scripts, these notes |

## How each node gets its value

Each node gets exactly one method: the first one in this order that it can use.

| Order | Method | Where | `quality` / `method` |
|---|---|---|---|
| 1 | Native sensor: RAPL, Pi 5 PMIC, INA3221 / hwmon, BMC, GPU, smart plug | bare metal, Pi 5, Jetson, servers | `measured` |
| 1b | Netdata agent with power charts (only if the node has no other sensor, `NETDATA=auto`) | where Netdata runs | `measured`, `exporter=netdata` |
| 2 | Cloud Energy (XGBoost on SPECpower, through swch-vm-power) | VMs whose host CPU is known | `estimated`, `cloud-energy-xgboost` |
| 3 | PowerJoular (per-board model) | Raspberry Pi 4 / 3 / Zero | `estimated`, `powerjoular` |
| 4 | Cloud Carbon Footprint formula | any other node without a sensor | `estimated`, `ccf-linear` |

A node with a measured source is never estimated.

## What is new

**Estimates for nodes in VMs**
- New `swch-vm-power` DaemonSet (`energy/derived/21-vm-power.yaml`) running Green Coding's Cloud Energy model, at
  a pinned version. It reads the host CPU from `/proc/cpuinfo`, predicts host power from CPU load (steal time
  excluded) and takes the VM's share (vCPUs ÷ host threads).
- If the host CPU can't be identified, it writes no value (`status="needs-host-spec"`) and the gateway falls back
  to CCF. You can describe the host in the ConfigMap `swch-vm-power-hosts` (template
  `energy/derived/hosts.example.yaml`).
- The CCF fallback uses the coefficients for the node's provider and architecture (AWS, Azure, GCP; Graviton
  coefficients for ARM). Each estimate carries `arch` and `coefficients` labels, and the Prometheus output now
  carries `method`.

**Devices and ARM**
- The PowerJoular 2.0.0 image is built by the release workflow, and `20-powerjoular.yaml` uses it (privileged, so
  it can read the board model). `deploy-energy.sh` deploys it on nodes labelled `energy-board=rpi`.
- swch-vm-power names ARM cores when `/proc/cpuinfo` has no model name.
- Only 64-bit OSes are supported. Guide: [energy-devices-and-arm.md](energy-devices-and-arm.md).

**Netdata**
- Detection, per node:
  - pods from the Helm chart (`app=netdata,role=child`);
  - pods annotated `swarmchestrate.eu/netdata=true`;
  - agents installed on the host, found by trying `<node IP>:19999/api/v1/info`.
- The gateway reads `/api/v1/allmetrics?format=json` and keeps only power and energy charts, as
  `netdata_<context>_<unit>`, with values unchanged.
- `NETDATA=auto | always | off` on the gateway (default `auto`).
- New `GET /energy/netdata` shows the agents found and whether each is used.
- `energy/optional/netdata-helmchart.yaml` installs Netdata if you want it (`NETDATA_INSTALL=yes`).

**EMS sidecar and UI**
- New collector option `layer: netdata` and a default collector `energy-netdata` (every 2 min). It sends
  `netdata_agent_up`, `netdata_agent_power_series` and `netdata_agent_used_as_source` per agent.
- Netdata readings arrive with `energy-native`.
- The collector type is renamed *Energy (native, plugs, Netdata, estimates)*.
- The UI demo now includes energy samples.

**Deployment**
- `deploy-energy.sh` runs six steps on one cluster: pre-checks, native layer, estimates on, swch-vm-power,
  PowerJoular, and a summary with one line per node. It can be re-run, and stops with the reason on any failure.
- `upgrade-hostA.sh`:
  - finds the registration token on its own (argument, environment, existing Secret, or host B over SSH);
  - now sets `ENERGY_DERIVED=true` and checks `/energy/estimates`.
- `upgrade-hostB.sh`:
  - adds the `energy-netdata` collector;
  - `ENERGY_ESTIMATES=on` switches the estimates collector on.
- `energy-host.sh`, `energy-cluster.sh` and `energy-ui.sh` also show the Cloud Energy, PowerJoular and Netdata
  results.

## Fixes

| Problem | Fix |
|---|---|
| UI: `energy-estimates` failed with `HTTP 409 … set ENERGY_DERIVED=true on the gateway` | `upgrade-hostA.sh` and `deploy-energy.sh` set `ENERGY_DERIVED=true`; one-line fix for a 0.4.0 gateway in the deploy guide §4 |
| `upgrade-hostB.sh` passed `OPTIMUSDB_URL` / `TRUST_CLUSTER` overrides as literal text | the values now reach the config update |
| CI had been failing since 0.3.0 (test import path) | tests import `test_client` directly |
| Embedded Python in the scripts failed on Python < 3.12 | rewritten as quoted heredocs |
| Prometheus output of estimates had no `method` label | added |
| Energy bundle picked up the hosts template | bundling follows `kustomization.yaml` |
| Several readings of one Netdata chart, rail, GPU or plug merged into one UI series | series are keyed by `index`, `rail`, `uuid`, `chip`, `sensor`, `plug`, `chart`, `dimension` |

## Defaults and behaviour changes

| Setting | 0.4.0 | 0.5.0 |
|---|---|---|
| `ENERGY_DERIVED` on host A's gateway | `false` | `true` (set by `upgrade-hostA.sh`; `ENERGY_DERIVED=false` to keep it off) |
| Generic manifests `deploy/k3s/swch-metrics-gateway*.yaml` | `false` | still `false`; `deploy-energy.sh` turns it on |
| `NETDATA` | – | `auto` |
| Default sidecar collectors | `energy-native`, `energy-plugs` on, `energy-estimates` off | same, plus `energy-netdata` on |

**Mixed versions.** A 0.5.0 sidecar can read a 0.4.0 gateway:
- `energy-netdata` shows `HTTP 404 on /energy/netdata` until that gateway is upgraded;
- `energy-estimates` shows HTTP 409 until estimates are on.

The other collectors are not affected.

## Deploy (short version)

Full commands, expected output and rollback: [deploy-energy-0.5.0.md](deploy-energy-0.5.0.md).

1. **Your PC:** commit and push, wait for CI to pass, then `git tag v0.5.0 && git push origin v0.5.0`. Wait for
   the Release workflow; it publishes the three images.
2. **Host B:** download `upgrade-hostB.sh` and `hostB-ems-sidecar-patch.yaml` from tag `v0.5.0`, then
   run `ENERGY_ESTIMATES=on bash upgrade-hostB.sh`.
3. **Host A:** download `upgrade-hostA.sh` and the four `energy/scripts/*.sh` from tag `v0.5.0`, then
   run `bash upgrade-hostA.sh` (gateway 0.5.0, `ENERGY_DERIVED=true`).
4. **Host A:** `sudo bash deploy-energy.sh`. Options: `HOSTS_FILE=hosts.yaml`, `VM_POWER=off`,
   `POWERJOULAR=off`, `NETDATA_INSTALL=yes`, `ESTIMATES=off`.
5. **Check:**
   - host A: `sudo sh energy-cluster.sh`;
   - host B: `sh energy-ui.sh`;
   - UI → Samples: `energy-estimates` should show `method=cloud-energy-xgboost` or `ccf-linear` for `epm-server`.

**Any other k3s cluster:** onboard it as before, then copy `deploy-energy.sh` there and run it. Nothing in it is
specific to host A. It works the same on clusters with VMs, Raspberry Pi, Jetson or ARM nodes, because each node
gets its exporters from its own labels.

## Verified and not yet verified

| Verified | Not yet verified on real hardware |
|---|---|
| 156 unit tests (gateway, collectors, swch-vm-power logic, Netdata detection with recorded API answers) | Pi 5 `pmic_read_adc` from the pod |
| CI builds swch-vm-power, trains the model and checks its metrics; compiles PowerJoular | PowerJoular image on a Pi 4 |
| Shell syntax of every script | Jetson rail names per module; IPMI in-band on ARM servers |
| Generated manifests and UI demo data rebuilt from the code | Netdata against real agents (chart names per collector) |

Estimates are estimates. Cloud Energy's model has about 10 % mean error on bare-metal servers. Inside a VM the
error is larger, because the other tenants on the host are not visible. CCF is a coarser linear model that counts
all memory, so it may over-estimate.
Details: [energy-estimates.md](energy-estimates.md).
