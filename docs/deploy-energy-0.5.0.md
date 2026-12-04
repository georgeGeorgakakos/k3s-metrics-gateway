# Deploy release 0.5.0 end to end (energy stack + Cloud Energy + Netdata)

What is in the release: [release-0.5.0.md](release-0.5.0.md).

Order: **release → host B → host A (or any k3s cluster) → host B estimates on → check in the UI.**
The overall picture (what is automatic per node, what is done once): [energy-e2e.md](energy-e2e.md).
Every script stops with `✗ … STOPPED.` and the reason when a step fails; all of them can be run again.

| Where | What runs there after this guide |
|---|---|
| GitHub | tag `v0.5.0`; images `ghcr.io/georgegeorgakakos/k3s-metrics-gateway:0.5.0`, `swch-vm-power:0.5.0` (amd64, arm64) and `powerjoular-sidecar:0.5.0` (arm64) |
| Host B (EMS, 193.225.251.34) | EMS sidecar 0.5.0 with collectors `energy-native`, `energy-plugs`, `energy-estimates`, `energy-netdata` |
| Host A (k3s + OptimusDB, 193.225.250.240) | gateway 0.5.0 with `ENERGY_DERIVED=true`; namespace `swch-energy`: NFD, energy-probe, node-exporter, (pi5-pmic, ipmi-exporter, GPU exporter where hardware exists), swch-vm-power on nodes without a sensor |

---

## 0. Release (your PC)

```powershell
cd "C:\Users\georg\OneDrive\Postgraduate Studies\Phd\Source Code\k3s-metrics-gateway"
git add -A -- . ":!docs/*.xlsx"
git commit -m "Release 0.5.0: Cloud Energy estimates, devices and ARM, Netdata, deploy-energy.sh"
git push
```

Wait until **CI** on `main` is green (Actions tab). CI also builds the swch-vm-power image and checks that it
trains the model and writes its metrics. Then:

```powershell
git tag v0.5.0
git push origin v0.5.0
```

Wait until the **Release** workflow for `v0.5.0` is green: it publishes both images. The tag must equal the
version in `pyproject.toml` (0.5.0), otherwise the Release workflow stops.

## 1. Host B: EMS sidecar 0.5.0

```bash
cd /opt/iccs/Scripts/SetupK3sMetric
B=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.5.0/deploy/hosts/hostB
sudo curl -fsSL $B/upgrade-hostB.sh -o upgrade-hostB.sh
sudo curl -fsSL $B/hostB-ems-sidecar-patch.yaml -o hostB-ems-sidecar-patch.yaml
bash upgrade-hostB.sh
```

Expect: `✓ image …:0.5.0`, the EMS restart, and `✓ gateway epm-server -> …`. The registration token stays the same.

## 2. Host A: gateway 0.5.0

```bash
cd /opt/iccs/Scripts/SetupK3sMetric
A=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.5.0
sudo curl -fsSL $A/deploy/hosts/hostA/upgrade-hostA.sh -o upgrade-hostA.sh
for f in deploy-energy.sh energy-host.sh energy-cluster.sh energy-ui.sh; do
  sudo curl -fsSL $A/energy/scripts/$f -o $f; done
bash upgrade-hostA.sh            # token is read from the existing Secret
```

Expect: `✓ registration token from secret …`, `✓ gateway -> v0.5.0`, `✓ … registered`.

## 3. Host A: energy stack, estimates and Cloud Energy

First see what the VM shows as CPU (this decides whether Cloud Energy recognises the host):

```bash
grep -m1 "model name" /proc/cpuinfo; nproc
```

Then deploy everything:

```bash
sudo bash deploy-energy.sh
```

| Step | What it does | Expect |
|---|---|---|
| 1 pre-checks | gateway version 0.5.0 and `/energy` API; downloads manifests from tag `v0.5.0`; pulls the swch-vm-power image | `✓ gateway 0.5.0` |
| 2 native | copies `swch-energy.yaml` into `/var/lib/rancher/k3s/server/manifests/`; waits for energy-probe, node-exporter and the node labels | `✓ node labels (power-source): epm-server=none` |
| 3 estimates | `ENERGY_DERIVED=true` on the gateway | `✓ ENERGY_DERIVED=true` |
| 4 vm-power | applies `21-vm-power.yaml`; shows what each pod detected | `matched 'Intel® Xeon® …'` and the host power curve, **or** `not found` / `not identified` |
| 5 powerjoular | applies `20-powerjoular.yaml` when nodes are labelled `energy-board=rpi` (Raspberry Pi 4 and older) | `✓ powerjoular ready on: pi4-01` or `no node labelled energy-board=rpi` |
| 6 result | one line per node: measured, PowerJoular, Cloud Energy or CCF, with the value | e.g. `✓ epm-server: estimated, cloud-energy-xgboost = 9.123 W (host xeon gold 6230r)` |

Options: `VM_POWER=off` (CCF only), `ESTIMATES=off` (native only), `HOSTS_FILE=hosts.yaml` (host descriptions),
`POWERJOULAR=off` (no PowerJoular on Pi 4 and older), `NETDATA_INSTALL=yes` (also install Netdata child
agents; existing Netdata agents are detected either way, see [energy-e2e.md §7](energy-e2e.md#7-netdata)).

Clusters with Raspberry Pi, Jetson or ARM nodes: same command. What happens on each device, and what the
device needs first (64-bit OS, `vcgencmd`, smart plugs), is in [energy-devices-and-arm.md](energy-devices-and-arm.md).

### If step 4 says the host is not identified

The VM shows a masked name (`Intel(R) Xeon(R) Processor`, `QEMU Virtual CPU`, `Common KVM processor`), a
cloud-only CPU (Xeon 8259CL, EPYC 7R13, …) or an ARM CPU. The node keeps the CCF estimate until you describe
the physical host (ask the cloud operator for the CPU model and sockets):

```bash
sudo curl -fsSL $A/energy/derived/hosts.example.yaml -o hosts.yaml
nano hosts.yaml                                   # fill in your node name(s)
sudo HOSTS_FILE=hosts.yaml bash deploy-energy.sh  # loads the ConfigMap and restarts swch-vm-power
```

## 4. Host B: turn the estimates collector on

```bash
cd /opt/iccs/Scripts/SetupK3sMetric
ENERGY_ESTIMATES=on bash upgrade-hostB.sh
```

(or in the UI: **Collectors → energy-estimates → enable**).

The collector needs `ENERGY_DERIVED=true` on every gateway it reads; otherwise the UI shows
`HTTP 409 on /energy/estimates … set ENERGY_DERIVED=true on the gateway`. `upgrade-hostA.sh` sets it (default
`ENERGY_DERIVED=true`; `ENERGY_DERIVED=false bash upgrade-hostA.sh` keeps estimates off), `deploy-energy.sh` too.
On a gateway that is not upgraded yet (0.4.0, CCF only):

```bash
sudo k3s kubectl -n swarm-system set env deploy/swch-metrics-gateway -c gateway ENERGY_DERIVED=true
sudo k3s kubectl -n swarm-system rollout status deploy/swch-metrics-gateway
```

Re-applying an old gateway manifest with `ENERGY_DERIVED=false` turns it off again.

## 5. Check

```bash
# host A
sudo sh energy-host.sh          # this node: native sources (none on a VM), textfile incl. cloud_energy.prom
sudo sh energy-cluster.sh       # cluster: labels, exporters, native, plugs, estimates with method
# host B
UI=http://localhost/swch-metrics-ui UI_PASSWORD=$(grep ' UI_PASSWORD:' hostB-ems.yaml | awk '{print $2}') sh energy-ui.sh
```

In the UI (http://193.225.251.34/swch-metrics-ui/): **Samples**, filter `energy-estimates`; every sample shows
`method=cloud-energy-xgboost` or `method=ccf-linear`. Filter `energy-netdata` for the Netdata agents per node
(none on `epm-server` unless Netdata runs there), and `energy-native` with search `netdata` for their readings.

Netdata, from host A:

```bash
KEY=$(grep ' API_KEY:' hostA-gateway.yaml | awk '{print $2}')
curl -s -H "X-API-Key: $KEY" 'http://localhost/swch-metrics/energy/netdata?refresh=true' | python3 -m json.tool
```

## Roll back

| What | Command (host A) |
|---|---|
| Cloud Energy only | `sudo k3s kubectl -n swch-energy delete ds/swch-vm-power cm/swch-vm-power-hosts` |
| Estimates | `sudo k3s kubectl -n swarm-system set env deploy/swch-metrics-gateway ENERGY_DERIVED-` |
| Whole energy stack | `sudo rm /var/lib/rancher/k3s/server/manifests/swch-energy.yaml && sudo k3s kubectl delete ns swch-energy` |
| Gateway version | `VERSION=0.4.0 bash upgrade-hostA.sh` |

Host B: `VERSION=0.4.0 bash upgrade-hostB.sh` with the 0.4.0 patch file; the backups of the deployment and the
client config are in `backup/`.

## Another k3s cluster

Onboard it as before (`make-autoregister-manifest.sh` on host B, apply the manifest on the cluster), then copy
`deploy-energy.sh` there and run `sudo bash deploy-energy.sh`. Nothing in the script is specific to host A.
