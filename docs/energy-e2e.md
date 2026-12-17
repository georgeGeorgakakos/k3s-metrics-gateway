# Energy monitoring end to end: from a new k3s cluster to the EMS UI

How the energy stack of release 0.5.0 gets onto a k3s cluster, what happens automatically on every node (VM,
bare metal, Raspberry Pi, Jetson, ARM), how the values travel to EMS, and what is done by hand once.

| For the details of | Read |
|---|---|
| each step's commands, expected output, roll back | [deploy-energy-0.5.0.md](deploy-energy-0.5.0.md) |
| how estimates are calculated (Cloud Energy, CCF) | [energy-estimates.md](energy-estimates.md) |
| Raspberry Pi, Jetson and ARM nodes | [energy-devices-and-arm.md](energy-devices-and-arm.md) |
| raw and calculated metrics, commands per source | [metrics-raw-and-calculated.md](metrics-raw-and-calculated.md) |
| manifests and exporters | [energy/README.md](../energy/README.md) |

## 1. The picture

![Energy monitoring end to end](figures/energy-e2e.drawio.svg)

Editable in draw.io: [`figures/energy-e2e.drawio.svg`](figures/energy-e2e.drawio.svg) (open it directly in
draw.io / diagrams.net; the drawing is stored inside the SVG) or [`figures/energy-e2e.drawio`](figures/energy-e2e.drawio).

Every value carries `quality` (`measured` / `estimated`) and, for estimates, `method`
(`cloud-energy-xgboost`, `ccf-linear`, `powerjoular`). A node with a sensor is never estimated; a node gets one
method only.

## 2. Once per cluster, on its k3s server

The same two steps whether the server is a cloud VM, a bare-metal machine or a Raspberry Pi.

| Step | Command | Result |
|---|---|---|
| 1. Gateway | `sudo cp swch-metrics-gateway-autoregister.yaml /var/lib/rancher/k3s/server/manifests/` (file made once on host B by `make-autoregister-manifest.sh`) | gateway 0.5.0 in `swarm-system`; it registers itself with host B; EMS starts polling it |
| 2. Energy | `sudo bash deploy-energy.sh` | native layer (k3s auto-deploys it), estimates on, swch-vm-power on sensorless nodes, PowerJoular on Pi 4 nodes; one line per node at the end |

Host A, which was onboarded earlier, uses `bash upgrade-hostA.sh` for step 1 instead.

k3s re-applies everything in its `manifests/` folder at every start, so the setup survives restarts and is
restored if deleted by hand.

## 3. Automatically, on every node, now and later

When a node joins the cluster (`k3s agent`), nothing is run by hand:

1. the **energy-probe** pod starts on it and looks at its hardware (device tree, powercap, hwmon, IPMI, PCI);
2. **Node Feature Discovery** labels the node: `power-source`, `energy-board`, `energy-bmc`, `energy-gpu`;
3. only the DaemonSets whose node selector matches start there;
4. the **gateway** finds the new exporter pods by label and serves their values; EMS shows them at the next poll.

| Node | Gets | Value | Quality |
|---|---|---|---|
| Cloud or private-cloud **VM** | swch-vm-power | Cloud Energy; CCF if the host CPU is not recognised | estimated |
| **x86 bare metal** | node-exporter rapl; ipmi-exporter / GPU exporter if present | RAPL joules, BMC watts, GPU watts | measured |
| **Raspberry Pi 5** | pi5-pmic, pipower | PMIC rail volts and amps; pipower: their sum in W | measured |
| **Jetson** | node-exporter hwmon | INA3221 rail volts and amps | measured |
| **Raspberry Pi 4 and older** | pipower (PowerJoular with `POWERJOULAR=on`; a smart plug if configured) | pipower model watts (plug: watts at the wall) | estimated (plug: measured) |
| **ARM server with BMC** | ipmi-exporter | BMC watts | measured |
| **ARM VM / ARM server without sensor** | swch-vm-power | CCF with ARM coefficients | estimated |

## 4. Examples

**k3s on a cloud VM** (like epm-server):
```bash
sudo cp swch-metrics-gateway-autoregister.yaml /var/lib/rancher/k3s/server/manifests/
sudo bash deploy-energy.sh
#  ✓ epm-server: estimated, cloud-energy-xgboost = … W (host …)        or
#  ✓ epm-server: estimated, ccf-linear = … W (needs-host-spec; coefficients aws)
```

**A whole k3s cluster on a Raspberry Pi 5** (server on the Pi): the same two commands on the Pi.
```bash
#  ✓ pi5-01: measured (pmic)
```

**Adding a Raspberry Pi 4 to an existing cluster**: nothing on the server.
```bash
# on the Pi (64-bit OS, memory cgroup enabled):
curl -sfL https://get.k3s.io | K3S_URL=https://<server>:6443 K3S_TOKEN=<node-token> sh -
# a minute later, on the server:
sudo sh energy-cluster.sh        # pi4-01: powerjoular_total_power_watts
```

**Adding a bare-metal x86 worker**: the same `k3s agent` join; it shows RAPL counters (and BMC watts if it has a
BMC) without further steps.

## 5. By hand, once, only where it applies

| Situation | Action |
|---|---|
| Host B, once for all clusters | `ENERGY_ESTIMATES=on bash upgrade-hostB.sh` (estimates collector on) |
| Any Raspberry Pi | 64-bit OS; `cgroup_memory=1 cgroup_enable=memory` in `/boot/firmware/cmdline.txt` (k3s needs it anyway) |
| Raspberry Pi 5 not on Raspberry Pi OS | `vcgencmd` available at `/usr/bin/vcgencmd` |
| Raspberry Pi 4 with a smart plug | add the plug to ConfigMap `swch-energy-plugs` |
| VM with a masked or cloud-only CPU name, or an ARM host | describe the host: `sudo HOSTS_FILE=hosts.yaml bash deploy-energy.sh` ([template](../energy/derived/hosts.example.yaml)) |
| ARM server whose BMC is not visible | load `ipmi_si` and `ipmi_devintf` |

## 6. Check, at any time

| Where | Command | Shows |
|---|---|---|
| on a node | `sudo sh energy-host.sh` | every native reading of that node and its textfile metrics |
| on the k3s server | `sudo sh energy-cluster.sh` | labels, exporters, native values, plugs, estimates with method |
| on the k3s server | `sudo bash deploy-energy.sh` | re-run: one line per node (measured / method and value) |
| on host B | `UI=… UI_PASSWORD=… sh energy-ui.sh` | what EMS received |
| in the UI | Samples → `energy-native`, `energy-plugs`, `energy-estimates`, `energy-netdata` | the same samples, per node; Netdata agents per node |

## 7. Netdata

Netdata reads the **same** hardware sources as the exporters of this stack, so where a site already runs it, the
gateway uses it as one more native source. Values are passed through unchanged (`quality="measured"`).

**How it is detected** (gateway, every call of `/energy/sources`, `/energy/metrics`, `/energy/netdata`, cached 30 s):

| Order | Where it looks | Address used |
|---|---|---|
| 1 | Pods with label `app=netdata,role=child` (official Helm chart; `NETDATA_SELECTOR`) | `hostIP:19999` (the chart runs on the host network), else pod IP |
| 2 | Pods annotated `swarmchestrate.eu/netdata=true` (port: annotation `swarmchestrate.eu/netdata-port`) | pod IP |
| 3 | Netdata installed directly on the host (apt / kickstart), for nodes not found above (`NETDATA_PROBE_NODES=true`) | node `InternalIP:19999` |

An address counts as Netdata only if `GET /api/v1/info` answers with a `version`.

**How data is collected.** `GET /api/v1/allmetrics?format=json` on each agent. A chart is kept when its unit is
power or energy (`W`, `mW`, `kW`, `J`, `kJ`, `Wh`, `kWh`). Each dimension becomes one sample named
`netdata_<context>_<unit>` (for example `netdata_powercap_intel_rapl_joules`, `netdata_ipmi_sensor_power_watts`,
`netdata_nvidia_smi_gpu_power_draw_watts`) with labels `chart`, `dimension`, `family`, `context`, plus the usual
`node`, `exporter="netdata"`, `unit`, `quality`. Charts in other units (CPU %, temperature) are ignored.

**When it is used** (`NETDATA` on the gateway):

| Mode | Effect |
|---|---|
| `auto` (default) | only on nodes with **no** other native source; this stack's exporters win where both exist, so nothing is counted twice |
| `always` | on every node where Netdata has power charts, next to the other sources |
| `off` | not detected, not read |

A node that gets readings from Netdata is a measured node: `/energy/estimates` does not estimate it.

**Install it (optional).** If Netdata is not there yet: `NETDATA_INSTALL=yes sudo -E bash deploy-energy.sh`
copies `energy/optional/netdata-helmchart.yaml` into `/var/lib/rancher/k3s/server/manifests/` (child agents only:
no parent, no cloud claiming, host network, every node). Host installs need nothing: step 3 finds them, as long as
port 19999 is reachable from the gateway pod.

**Check.**

```bash
curl -s -H "X-API-Key: $KEY" 'localhost:8000/energy/netdata?refresh=true' | python3 -m json.tool
curl -s -H "X-API-Key: $KEY" 'localhost:8000/energy/metrics?exporter=netdata'
sudo sh energy-host.sh        # on a node: local agent and its power charts
sudo sh energy-cluster.sh     # per node: netdata found / via / used as source
```

**In the UI.** Netdata readings come with the `energy-native` collector (Samples → `energy-native`, search
`netdata`; labels `exporter="netdata"`, `chart`, `dimension`, …). The `energy-netdata` collector (`layer: netdata`,
every 2 min) sends the agent list: `netdata_agent_up`, `netdata_agent_power_series`, `netdata_agent_used_as_source`
per node, labelled `via`, `version`, `url`, `mode`.

**What Netdata covers, per device:**

| Device | Netdata collector | This stack |
|---|---|---|
| Intel/AMD bare metal | Power Capping (RAPL powercap) | node-exporter rapl |
| Server with BMC | IPMI (FreeIPMI or Go), watts | ipmi-exporter (DCMI) |
| Jetson, NVIDIA GPU | NVIDIA Jetson, Nvidia GPU / DCGM | node-exporter hwmon, nvidia-gpu-exporter |
| hwmon power sensors | Linux Hardware Sensors (libsensors) | node-exporter hwmon |
| Redfish-only server | Redfish | none: **Netdata adds coverage here** |
| Raspberry Pi 5 | none: the PMIC is read with `vcgencmd pmic_read_adc`, not hwmon | pi5-pmic |
| Raspberry Pi 4 and older | none: no sensor, no model | PowerJoular, smart plug |
| Cloud VM | none: no sensor visible | Cloud Energy / CCF |

Netdata is a full agent (collectors, database, dashboard), heavier per node than these exporters, which matters
on Pi-class devices. So it is used where it already runs, or where it adds a source (Redfish), not as a replacement.

Sources: Netdata integrations, Hardware and Sensors (https://learn.netdata.cloud/docs/data-collection/hardware-devices-and-sensors);
Power Capping (https://learn.netdata.cloud/docs/data-collection/linux-systems/kernel/power-capping);
IPMI (https://learn.netdata.cloud/docs/collecting-metrics/collectors/hardware-and-sensors/ipmi-go-collector);
REST API (https://learn.netdata.cloud/docs/netdata-agent/rest-api);
Helm chart (https://github.com/netdata/helmchart);
Raspberry Pi 5 PMIC (https://learn.arm.com/learning-paths/cross-platform/rpi5-energy-per-token/read-the-pmic/).

## 8. What is still to verify on real hardware

Pi 5 `pmic_read_adc` from the pod, the PowerJoular image on a Pi 4, Jetson rail names per module, IPMI in-band
on ARM servers, Netdata detection and chart names against real agents (tested with recorded API answers only). Details in [energy-devices-and-arm.md §10](energy-devices-and-arm.md#10-limits-and-what-is-still-to-verify-on-hardware).
