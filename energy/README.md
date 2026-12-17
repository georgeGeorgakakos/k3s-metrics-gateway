# Energy metrics for Swarmchestrate k3s clusters

> All other metrics (CPU, memory, network, restarts, events …), raw and calculated: [docs/metrics-raw-and-calculated.md](../docs/metrics-raw-and-calculated.md).

Every node of a Swarmchestrate k3s cluster reports its power and energy **as its own hardware
measures it**: edge boards, bare-metal servers, GPU nodes, cloud bare-metal instances. The values
reach EMS through the same path as every other metric: energy exporters, then the k3s Metrics
Gateway, then the EMS sidecar, then EMS and the swch-metrics-ui.

There are two layers, and they are never mixed:

| Layer | What | Where | Label |
|---|---|---|---|
| **Native** (default) | Values exactly as the hardware or its vendor tool reports them: RAPL joule counters, PMIC / INA3221 rail volts and amps, BMC and GPU watts, smart-plug watts. No calculation anywhere. | `GET /energy/metrics`, `GET /energy/plugs` | `quality="measured"` |
| **Derived** (optional) | Estimates for nodes that have **no** native source: on VMs the Cloud Energy model (XGBoost on SPECpower, `swch-vm-power`), with the Cloud Carbon Footprint model as fallback; pipower (PiEnergyMetrics_estimator, default) or PowerJoular on Raspberry Pi 4 and older. | `GET /energy/estimates` (needs `ENERGY_DERIVED=true`) | `quality="estimated"`, `method=…` |

Full description of the estimates, why VMs have no native source, and ready-made alternatives: [docs/energy-estimates.md](../docs/energy-estimates.md).
End to end (once per cluster, automatic per node, path to EMS): [docs/energy-e2e.md](../docs/energy-e2e.md).

Nodes with a native source are never estimated. Watts from RAPL counters, sums of rails and
per-pod splits are left to the consumer (EMS) on purpose, so every number that leaves the cluster
comes straight from the hardware.

---

## What each node reports

| Node type | Native source | Exporter (manifest) | Metric (unchanged) | Unit |
|---|---|---|---|---|
| Intel / AMD bare metal (on-prem, cloud `.metal`) | RAPL powercap | node-exporter `rapl` (03) | `node_rapl_package_joules_total`, `node_rapl_dram_joules_total`, `node_rapl_core_joules_total` | J, cumulative |
| Server with a BMC (any CPU) | IPMI DCMI power reading | ipmi-exporter (05) | `ipmi_dcmi_power_consumption_watts` | W, whole server |
| Server with an ACPI power meter, ARM server | hwmon power sensor | node-exporter `hwmon` (03) | `node_hwmon_power_watt`, `node_hwmon_power_average_watt` | W |
| Raspberry Pi 5 | PMIC ADC (`vcgencmd pmic_read_adc`) | pi5-pmic (04) | `pi_pmic_rail_volts{rail}`, `pi_pmic_rail_amps{rail}` | V, A per rail |
| NVIDIA Jetson | INA3221 power monitor (hwmon) | node-exporter `hwmon` (03) | `node_hwmon_in_volts`, `node_hwmon_curr_amps`, `node_hwmon_sensor_label` (rail names) | V, A per rail |
| NVIDIA data-centre / desktop GPU | NVML (`nvidia-smi`) | nvidia-gpu-exporter (06) | `nvidia_smi_power_draw_watts` | W per GPU |
| Any device behind a smart plug | Plug's own meter (Shelly Gen1/Gen2, Tasmota) | gateway reads the plug (07) | `smartplug_power_watts`, `smartplug_energy_watt_hours_total`, … | W, Wh / Wmin / kWh |
| Raspberry Pi 4 / 3 / Zero | **none** | smart plug (07), or derived: pipower (`derived/22`, default) or PowerJoular (`derived/20`) | `pipower_power_watts{backend="model"}`, `powerjoular_total_power_watts` | W, *estimated* |
| Cloud VM (EC2, Azure VM, GCE, OpenStack) | **none**: the hypervisor hides RAPL and there is no BMC access | derived: swch-vm-power, Cloud Energy model (`derived/21`); fallback: gateway, CCF model | `cloud_energy_power_watts`; fallback `energy_estimated_power_watts` | W, *estimated* |
| On-prem VM | **none per VM** (the host's RAPL / BMC measure the whole host) | measure the hypervisor host instead | – | – |

Every node also exposes `energy_power_source_info{source,board,gpu,bmc} 1`: what the energy-probe
found.

---

## Architecture

```mermaid
flowchart TB
  subgraph HOSTA["k3s cluster (host A), any number of nodes"]
    direction TB
    APPLY["kubectl apply -k energy/manifests<br/>or k3s auto-deploy folder"]
    PROBE["energy-probe (every node)<br/>reads /sys, detects the source"]
    NFD["Node Feature Discovery<br/>labels power-source, energy-board,<br/>energy-gpu, energy-bmc"]
    subgraph EXP["namespace swch-energy: exporters, chosen by node label"]
      NE["node-exporter :9100<br/>rapl · hwmon · textfile"]
      PMIC["pi5-pmic<br/>vcgencmd → textfile"]
      IPMI["ipmi-exporter :9290<br/>BMC DCMI watts"]
      GPU["nvidia-gpu-exporter :9835<br/>NVML watts"]
    end
    PLUG["smart plugs<br/>(ConfigMap swch-energy-plugs)"]
    GW["swch-metrics-gateway (swarm-system)<br/>/energy/sources · /energy/metrics<br/>/energy/plugs · /energy/estimates"]
  end
  subgraph HOSTB["EMS host (host B)"]
    SC["swch-metrics-client (EMS sidecar)<br/>collectors type energy"]
    EMS["EMS server<br/>STOMP /topic/swch_k3s_*"]
    UI["swch-metrics-ui :8090<br/>Dashboard · Samples"]
  end
  APPLY --> PROBE --> NFD --> EXP
  PMIC --> NE
  NE --> GW
  IPMI --> GW
  GPU --> GW
  PLUG --> GW
  GW --> SC
  SC --> EMS
  SC --> UI
```

How a node gets its exporters: the energy-probe (02) runs on every node, reads `/sys` and writes
`/etc/kubernetes/node-feature-discovery/features.d/energy`. NFD (01) turns that file into node
labels, and each DaemonSet selects nodes by label. A node that joins later gets its exporters
within about a minute, with no manual step.

How the gateway finds the exporters: every exporter pod carries the label
`swarmchestrate.eu/energy-exporter=true` and the annotations `swarmchestrate.eu/energy-port` and
`swarmchestrate.eu/energy-path`. The gateway lists those pods, scrapes them by pod IP, keeps only
the energy metric families (see `NATIVE_PREFIXES` in `src/swch_metrics/gateway/energy.py`), and adds
`node`, `exporter`, `unit` and `quality` labels. It does not change any value.

---

## Files

```
energy/
├── README.md                      this file
├── manifests/                     NATIVE layer: kubectl apply -k energy/manifests
│   ├── 00-namespace.yaml          namespace swch-energy
│   ├── 01-nfd-helmchart.yaml      Node Feature Discovery (k3s Helm controller)
│   ├── 02-energy-probe.yaml       detection only, every node
│   ├── 03-node-exporter.yaml      rapl, hwmon, textfile, every node
│   ├── 04-pi5-pmic.yaml           Raspberry Pi 5 PMIC rails
│   ├── 05-ipmi-exporter.yaml      BMC power (servers with /dev/ipmi0)
│   ├── 06-nvidia-gpu-exporter.yaml  NVIDIA GPU power
│   ├── 07-smart-plugs.yaml        smart plugs list (empty by default)
│   ├── 10-networkpolicy.yaml      exporters reachable only from the gateway
│   └── kustomization.yaml
├── derived/                       DERIVED layer (optional): kubectl apply -k energy/derived
│   ├── 20-powerjoular.yaml        Raspberry Pi 4 and older (optional since 0.6.0)
│   ├── 22-pipower.yaml            pipower on every Raspberry Pi (PMIC on Pi 5, model on Pi 4): docs/energy-pipower.md
│   ├── 21-vm-power.yaml           nodes in VMs: Cloud Energy model + per-node host description
│   ├── hosts.example.yaml         host descriptions for swch-vm-power (masked / cloud / ARM CPUs)
│   ├── images/powerjoular-sidecar/  PowerJoular 2.0.0 image (built by the release workflow, arm64)
│   ├── images/pipower/            pipower image (PiEnergyMetrics_estimator at a pinned commit; arm64 + amd64)
│   ├── images/vm-power/           swch-vm-power image (built by the release workflow)
│   └── kustomization.yaml
├── optional/
│   └── netdata-helmchart.yaml     Netdata child agents (k3s Helm controller); deploy-energy.sh NETDATA_INSTALL=yes
└── scripts/
    ├── deploy-energy.sh           deploy native + estimates + Cloud Energy on one cluster and check it
    ├── energy-host.sh             every native reading of ONE host (run on the node)
    ├── energy-cluster.sh          every reading of the cluster through the gateway
    └── energy-ui.sh               the readings as the EMS sidecar / UI sees them
deploy/k3s/swch-energy.yaml        all of energy/manifests in one file, for the k3s auto-deploy folder
```

Code: `src/swch_metrics/gateway/energy.py` (discovery, pass-through, plugs, estimates), the
`/energy/*` routes in `gateway/app.py`, the `energy` collector in `client/collectors/builtin.py`,
tests in `tests/test_energy.py`.

---

## Deploy (once per cluster)

**1. Prepare the nodes that need it** (one time per hardware type, see [Per-case setup](#per-case-setup)):
NVIDIA driver and container toolkit on GPU nodes; nothing on the other node types.

**2. Deploy the energy exporters** on the k3s server (host A):

```bash
kubectl apply -k energy/manifests
# or let k3s apply it (also after restarts), like the gateway manifest:
sudo cp deploy/k3s/swch-energy.yaml /var/lib/rancher/k3s/server/manifests/
```

**3. Gateway.** It must run release 0.4.0 or newer (the first with the `/energy/*`
endpoints); `upgrade-hostA.sh` installs it. Then re-render and re-apply its manifest. Add `--energy-derived` only if you want the estimates layer:

```bash
python3 scripts/render_manifest.py -o deploy/k3s/swch-metrics-gateway.yaml            # native only
python3 scripts/render_manifest.py --energy-derived -o deploy/k3s/swch-metrics-gateway.yaml
sudo cp deploy/k3s/swch-metrics-gateway.yaml /var/lib/rancher/k3s/server/manifests/
# or, on a running gateway:
kubectl -n swarm-system set env deploy/swch-metrics-gateway ENERGY_NAMESPACE=swch-energy ENERGY_DERIVED=false
```

**4. EMS sidecar (host B).** The default client config already has the collectors
`energy-native`, `energy-plugs`, `energy-netdata` (on) and `energy-estimates` (off). If the sidecar runs a config
saved earlier from the UI, add them once (`upgrade-hostB.sh` does it, or UI → **Collectors** → type *Energy* →
**Add**, or paste into the config):

```yaml
collectors:
  - {id: energy-native, type: energy, interval: 30s, params: {layer: native}}
  - {id: energy-plugs, type: energy, interval: 30s, params: {layer: plugs}}
  - {id: energy-estimates, type: energy, interval: 60s, enabled: false, params: {layer: estimates}}
  - {id: energy-netdata, type: energy, interval: 2m, params: {layer: netdata}}
```

`layer: netdata` reads `/energy/netdata` (gateway 0.5.0+) and sends, per Netdata agent, `netdata_agent_up` (1/0),
`netdata_agent_power_series` (power/energy series it exposes) and `netdata_agent_used_as_source` (1/0), labelled
`node`, `via`, `version`, `url`, `mode`. The Netdata readings themselves (`netdata_*`) arrive with `energy-native`.

An `energy-estimates` error `HTTP 409 … set ENERGY_DERIVED=true on the gateway` means that gateway has the derived
layer off: `upgrade-hostA.sh` (0.5.0) turns it on, or on a running gateway
`sudo k3s kubectl -n swarm-system set env deploy/swch-metrics-gateway -c gateway ENERGY_DERIVED=true`.

**5. Optional derived layer:** `sudo bash energy/scripts/deploy-energy.sh` (or `kubectl apply -k energy/derived`:
PowerJoular on Raspberry Pi 4 and older, swch-vm-power on VMs), set `ENERGY_DERIVED=true` on the gateway, and
enable `energy-estimates` in the sidecar.

**6. Check:** `sh energy/scripts/energy-cluster.sh` (host A) and `sh energy/scripts/energy-ui.sh` (host B).

---

## Per-case setup

| Case | One-time preparation | What runs there | Check on the host |
|---|---|---|---|
| Intel bare metal | none (`intel_rapl_common` loads by default) | node-exporter | `sudo cat /sys/class/powercap/intel-rapl:0/energy_uj` |
| AMD bare metal (Zen) | kernel 5.11 or newer | node-exporter | same as Intel (AMD uses the `intel-rapl` zone names) |
| Cloud bare metal (`.metal`) | none | node-exporter | same as Intel |
| Server with a BMC | `modprobe ipmi_devintf ipmi_si` (makes `/dev/ipmi0`) | ipmi-exporter | `sudo ipmitool dcmi power reading` |
| Raspberry Pi 5 | Raspberry Pi OS 64-bit (provides `/usr/bin/vcgencmd`) | node-exporter, pi5-pmic | `vcgencmd pmic_read_adc` |
| NVIDIA Jetson | JetPack 5 or newer | node-exporter | `grep -l ina3221 /sys/class/hwmon/*/name` |
| ARM server | board with hwmon power sensors | node-exporter | `ls /sys/class/hwmon/*/power*_input` |
| NVIDIA GPU node | driver + nvidia-container-toolkit, then `sudo systemctl restart k3s` (or `k3s-agent`) | + nvidia-gpu-exporter | `nvidia-smi --query-gpu=power.draw --format=csv` |
| Raspberry Pi 4 / older | none natively. Add a smart plug to `07-smart-plugs.yaml`, or use the derived layer | node-exporter (+ powerjoular if derived) | – |
| Cloud VM | none natively. Derived layer only | node-exporter (returns no energy series) | – |
| On-prem VM | none per VM. Measure the hypervisor host, which is bare metal | node-exporter | – |

**Manual override.** If detection is wrong for a node, write the source on that host; the probe
uses it on its next pass (every 5 minutes):

```bash
echo rapl | sudo tee /etc/swch-energy/power-source     # rapl | pmic | hwmon | none
```

**Smart plugs.** List them in `energy/manifests/07-smart-plugs.yaml`. The gateway pod must reach
the plug's IP.

```yaml
plugs:
  - {id: plug-pi4-01, node: pi4-01, url: http://192.168.10.50, kind: shelly-gen2, channel: 0}
  - {id: plug-nuc-01, node: nuc-01, url: http://192.168.10.51, kind: tasmota}
```

---

## Get the readings

### 1. Directly on a host (the node itself)

```bash
sudo sh energy/scripts/energy-host.sh        # hardware readings + what k3s exposes on this host
sudo sh energy/scripts/energy-host.sh hw     # hardware only, works without Kubernetes
sudo sh energy/scripts/energy-host.sh k3s    # labels, textfile metrics, this host's exporters
```

The same readings by hand, in native units:

```bash
# RAPL (Intel / AMD): microjoules since boot, per zone
for z in /sys/class/powercap/intel-rapl:*; do echo "$z $(cat $z/name) $(sudo cat $z/energy_uj)"; done
# hwmon: power µW, voltage mV, current mA (Jetson INA3221, ARM servers, ACPI meter)
grep -H . /sys/class/hwmon/hwmon*/{name,power*_input,in*_input,curr*_input} 2>/dev/null
# Raspberry Pi 5 PMIC: V and A per rail
vcgencmd pmic_read_adc
# NVIDIA GPU: W
nvidia-smi --query-gpu=index,name,power.draw --format=csv
# BMC: W
sudo ipmitool dcmi power reading
# What the probe decided, and the textfile metrics
cat /etc/kubernetes/node-feature-discovery/features.d/energy
cat /var/lib/swch-energy/textfile/*.prom
# node-exporter on this node (pod IPs are reachable from the node itself)
IP=$(kubectl -n swch-energy get pod -l app.kubernetes.io/name=node-exporter \
      --field-selector spec.nodeName=$(hostname) -o jsonpath='{.items[0].status.podIP}')
curl -s http://$IP:9100/metrics | grep -E '^(node_rapl_|node_hwmon_(power|in_volts|curr_amps)|pi_pmic_|energy_power_source_info)'
```

### 2. The whole cluster, through the gateway (on host A)

```bash
sh energy/scripts/energy-cluster.sh                    # sources, native metrics, plugs, estimates
sh energy/scripts/energy-cluster.sh metrics            # native metrics, Prometheus text
sh energy/scripts/energy-cluster.sh node <node-name>   # one node
```

By hand:

```bash
kubectl get nodes -L feature.node.kubernetes.io/power-source,feature.node.kubernetes.io/energy-board,feature.node.kubernetes.io/energy-gpu,feature.node.kubernetes.io/energy-bmc
kubectl -n swarm-system port-forward svc/swch-metrics-gateway 8000 &
KEY=$(kubectl -n swarm-system get secret swch-metrics-gateway-auth -o jsonpath='{.data.API_KEY}' | base64 -d)
curl -s -H "X-API-Key: $KEY" localhost:8000/energy/sources | jq
curl -s -H "X-API-Key: $KEY" 'localhost:8000/energy/metrics?format=prometheus'
curl -s -H "X-API-Key: $KEY" 'localhost:8000/energy/metrics?node=<node>&metric=node_rapl_' | jq '.samples'
curl -s -H "X-API-Key: $KEY" 'localhost:8000/energy/plugs?format=prometheus'
curl -s -H "X-API-Key: $KEY" localhost:8000/energy/estimates | jq   # derived layer, if enabled
```

From another host, use the gateway's public URL instead of the port-forward, for example
`http://<host-A>/swch-metrics/energy/metrics`.

### 3. From the EMS sidecar UI (host B)

In the browser, at `http://<ems-host>/swch-metrics-ui/`:

- **Dashboard → Live metrics:** pick an energy metric in the selector, for example
  `swch_k3s_node_rapl_package_joules_total`, `swch_k3s_pi_pmic_rail_amps`,
  `swch_k3s_ipmi_dcmi_power_consumption_watts` or `swch_k3s_nvidia_smi_power_draw_watts`.
  Each line is one node, or one zone / rail / GPU of a node (`node/index`, `node/rail`).
- **Samples:** collector `energy-native` (or `energy-plugs`, `energy-estimates`, `energy-netdata`) shows exactly what
  is sent to EMS, with the labels `node`, `exporter`, `unit` and `quality`.
- **Collectors:** run `energy-native` now, change its interval, or enable `energy-estimates`.
- **Topology:** every node lists its `energy` block (power source, board, GPU, BMC), and the
  endpoint catalog lists the `/energy/*` endpoints with their availability.

From a shell, against the same UI:

```bash
UI=http://<ems-host>/swch-metrics-ui UI_PASSWORD='<ui password>' sh energy/scripts/energy-ui.sh
# or by hand
curl -s -u admin:$UI_PASSWORD -X POST $UI/api/collectors/energy-native/run | jq '.count'
curl -s -u admin:$UI_PASSWORD "$UI/api/samples?collector=energy-native&limit=50" | jq '.[] | {metric, value, node: .labels.node, unit: .labels.unit}'
curl -s -u admin:$UI_PASSWORD "$UI/api/series?metric=swch_k3s_node_rapl_package_joules_total" | jq
```

### 4. In EMS

Each sample goes to `/topic/<metric>` on the EMS broker, for example
`/topic/swch_k3s_node_rapl_package_joules_total` or `/topic/swch_k3s_pi_pmic_rail_volts`, with the
sidecar's usual labels (`swarm_id`, `cluster`, …) plus `node`, `exporter`, `unit` and `quality`.

---

## Gateway API

| Endpoint | Parameters | Returns |
|---|---|---|
| `GET /energy/sources` | – | Per node: `power_source`, `board`, `gpu`, `bmc`, `native_sources`, `has_native_power`, `provider`, `exporters` |
| `GET /energy/metrics` | `node`, `exporter`, `metric` (name prefix), `format=json\|prometheus` | `{exporters, samples[], errors[]}`. Each sample has `node, exporter, name, labels, value, type, unit, quality` |
| `GET /energy/plugs` | `format` | Smart-plug samples, same shape |
| `GET /energy/netdata` | `refresh=true` (skip the 30 s cache) | Netdata agents found per node (`via`: helm-pod, annotation, host-probe), their power/energy charts and whether each is used as the node's native source |
| `GET /energy/estimates` | `format` | Derived samples with `method` and `inputs`; HTTP 409 unless `ENERGY_DERIVED=true` |
| `GET /capabilities` | – | Adds `"energy exporters": true` when exporters run |
| `GET /topology` | – | Per node `energy{...}` and `metrics.energy`; endpoint catalog includes `/energy/*` |

Gateway settings: `ENERGY_NAMESPACE` (default `swch-energy`), `ENERGY_DERIVED` (default `false`),
`ENERGY_PLUGS_CONFIGMAP` (default `swch-energy-plugs`), `ENERGY_SCRAPE_TIMEOUT` (default `5` s),
`ENERGY_NATIVE_PREFIXES` (comma-separated, overrides the metric families kept), Netdata
(`NETDATA=auto|always|off`, `NETDATA_SELECTOR`, `NETDATA_PORT`, `NETDATA_PROBE_NODES`, `NETDATA_TIMEOUT`,
`NETDATA_CACHE_SECONDS`; see [docs/energy-e2e.md §7](../docs/energy-e2e.md#7-netdata)), and for the derived
layer `ENERGY_CCF_MIN_WATTS`, `ENERGY_CCF_MAX_WATTS`, `ENERGY_CCF_MEMORY_W_PER_GB`.

---

## Derived layer: how the estimates are made

Used **only** for nodes where `has_native_power` is false. Every step, input and limit is in
[docs/energy-estimates.md](../docs/energy-estimates.md).

**Cloud / generic VM: Cloud Energy model (`swch-vm-power`, `derived/21-vm-power.yaml`).** Green
Coding's XGBoost model trained on ~490 SPECpower servers predicts the *host's* wall power from its CPU
(read from the VM's `/proc/cpuinfo` and looked up in Cloud Energy's CPU data, or set per node in
ConfigMap `swch-vm-power-hosts`); the VM gets `host power at its load × vCPUs / host threads`.
Metrics: `cloud_energy_power_watts`, `cloud_energy_joules_total`, `cloud_energy_info{…}`;
`method="cloud-energy-xgboost"`. If the host CPU cannot be identified it writes no value and the
gateway falls back to CCF.

**Fallback: Cloud Carbon Footprint linear model**, computed by the gateway from data it
already has (metrics-server CPU usage, node capacity, providerID):

```
W = vCPUs × (min + u × (max − min)) + memory_GB × 0.392
u = node CPU usage (cores) / vCPUs
min / max (W per vCPU): AWS 0.74 / 3.5 · Azure 0.78 / 3.76 · GCP 0.71 / 4.26 (provider unknown: AWS)
```

Source: [cloudcarbonfootprint.org/docs/methodology](https://www.cloudcarbonfootprint.org/docs/methodology/).
The inputs used are returned in each sample's `inputs`. Different published models disagree by
2× or more for the same VM; the Teads per-instance curves are an alternative. Use estimates for
relative comparisons, and run energy experiments on bare metal or `.metal` instances when the
numbers must be measured.

**Raspberry Pi 4 / 3 / Zero: PowerJoular**, whose research regression models turn CPU utilisation
into CPU power. The release workflow builds the image (`ghcr.io/georgegeorgakakos/powerjoular-sidecar`,
linux/arm64) and `deploy-energy.sh` deploys it on nodes labelled `energy-board=rpi`. A smart plug gives a
measured value instead. Every device and ARM case in detail: [docs/energy-devices-and-arm.md](../docs/energy-devices-and-arm.md).

---

## Security

- The exporters read host files **read-only**. They run as root only where the kernel requires it
  (`energy_uj` is root-only), with all capabilities dropped and read-only root file systems.
- Two pods are privileged, because each needs a device: `pi5-pmic` (`/dev/vcio`, host root mounted
  read-only for `vcgencmd`) and `ipmi-exporter` (`/dev/ipmi0`). Neither accepts any traffic.
- `10-networkpolicy.yaml`: the exporters accept connections only from the gateway pods in
  `swarm-system`. The gateway itself keeps its `X-API-Key` protection.
- RAPL readings are a known side channel (PLATYPUS). They are kept inside the cluster and leave it
  only through the authenticated gateway.

---

## Limits, and what to check on real hardware

Tested here: the gateway and collector code (`tests/test_energy.py`: discovery, pass-through
without any value change, filters, Prometheus output, smart plugs, estimates, topology), the
manifests (schema validation), the probe against simulated `/sys` trees (x86 + GPU + BMC, Pi 5,
Pi 4, Jetson, VM, override), and the Pi 5 parser against sample `vcgencmd` output.

Check on your hardware:

- `chroot /host /usr/bin/vcgencmd` on a Pi 5. Set `VCGENCMD` if your OS keeps it elsewhere.
- The ipmi-exporter image tag and its in-band (local `/dev/ipmi0`) mode on your server. Older
  versions name the metric `ipmi_dcmi_power_consumption_current_watts`; both are passed through.
- Jetson rail names (`node_hwmon_sensor_label`) on your JetPack version.
- The PowerJoular image build for ARM (Ada toolchain), derived layer only.
- Image tags (node-exporter `v1.11.0`, ipmi-exporter `v1.10.1`, nvidia_gpu_exporter `1.4.1`,
  NFD chart `0.18.3`): pin what you have tested.

## Troubleshooting

| Symptom | Look at |
|---|---|
| Node has no `power-source` label | `kubectl -n swch-energy logs -l app.kubernetes.io/name=energy-probe --prefix`; NFD pods in `node-feature-discovery` |
| `/energy/metrics` has `errors` | The pod named there: is it Running, and is the NetworkPolicy letting the gateway in? |
| `capabilities` says "none running in namespace swch-energy" | `ENERGY_NAMESPACE` on the gateway, and whether the exporter pods have the label `swarmchestrate.eu/energy-exporter=true` |
| RAPL series missing on bare metal | `ls /sys/class/powercap/`; RAPL disabled in BIOS; AMD kernel older than 5.11 |
| Pi 5 rails missing | `kubectl -n swch-energy logs ds/pi5-pmic` ("returned no rails") |
| Sidecar shows no `energy-*` samples | The collectors exist in its config (Collectors tab), and the gateway is at this version (`/energy/sources` returns 200) |
