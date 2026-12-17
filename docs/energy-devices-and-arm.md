# Energy on Raspberry Pi, Jetson and ARM nodes

What happens on each kind of device or ARM node in release 0.5.0: how the node is classified, what is
installed on it, where each number comes from, what is measured and what is estimated, what the device needs
first, and how to check it. The general description of the estimates is in
[energy-estimates.md](energy-estimates.md); deployment in [deploy-energy-0.5.0.md](deploy-energy-0.5.0.md).

## 1. Summary

| Device / node | Native source | What runs there (namespace `swch-energy`) | Metric families | Quality | Method |
|---|---|---|---|---|---|
| **Raspberry Pi 5** | PMIC (on-board power management chip) | energy-probe, node-exporter, **pi5-pmic**, **pipower** (0.6.0) | `pi_pmic_rail_volts`, `pi_pmic_rail_amps` per rail; `pipower_power_watts{backend="pmic"}` (sum of rail V×I, by pipower) | measured | none (values copied) |
| **NVIDIA Jetson** | INA3221 current/voltage monitors | energy-probe, node-exporter (hwmon) | `node_hwmon_in_volts`, `node_hwmon_curr_amps` per rail | measured | none (values copied) |
| **Raspberry Pi 4 / 400 / 3 / 2 / Zero W**, with a smart plug | none on the board; the plug measures at the wall | energy-probe, node-exporter; the gateway reads the plug | `smartplug_power_watts`, `smartplug_energy_*_total` | measured | none (values copied) |
| **Raspberry Pi 4 / 400 / 3 / 2 / Zero W**, no plug | none | energy-probe, node-exporter, **pipower** (0.6.0, default); **powerjoular** with `POWERJOULAR=on` | `pipower_power_watts{backend="model"}`; `powerjoular_total_power_watts`, `powerjoular_cpu_power_watts` | estimated | `pipower-model`; `powerjoular` |
| **ARM server, bare metal** (e.g. Ampere Altra) with BMC or hwmon power | BMC (IPMI DCMI) or hwmon power sensor | energy-probe, node-exporter, ipmi-exporter if BMC | `ipmi_dcmi_power_consumption_watts`, `node_hwmon_power_*` | measured | none |
| **ARM server without a sensor, or ARM cloud VM** (AWS Graviton, Azure/GCP/OCI Ampere) | none | energy-probe, node-exporter, **swch-vm-power** | `energy_estimated_power_watts` (gateway); `cloud_energy_*` only if the host is described | estimated | `ccf-linear` with ARM coefficients; `cloud-energy-xgboost` with a host description |

Every node always gets `energy_power_source_info{source,board,gpu,bmc} 1` from the energy-probe, which says
what was detected. A node with a native source is never estimated.

From release 0.6.0 every Raspberry Pi also runs **pipower** ([PiEnergyMetrics_estimator](https://github.com/georgeGeorgakakos/PiEnergyMetrics_estimator)): see [energy-pipower.md](energy-pipower.md).

## 2. Prerequisites on every ARM or edge node

| Need | Why | Check on the device |
|---|---|---|
| **64-bit OS** (Raspberry Pi OS 64-bit, Ubuntu arm64, JetPack/L4T) | All images of the stack are published for `linux/amd64` and `linux/arm64` only (gateway, swch-vm-power, Node Feature Discovery); PowerJoular for `linux/arm64`. A 32-bit (armhf) OS cannot run them. | `uname -m` → `aarch64` |
| **k3s agent joined to the cluster** | the DaemonSets are scheduled by k3s | `sudo k3s kubectl get nodes -o wide` on the server |
| **Memory cgroup enabled** (Raspberry Pi OS: `cgroup_memory=1 cgroup_enable=memory` in `/boot/firmware/cmdline.txt`) | k3s requirement on Raspberry Pi; without it metrics-server, and so CPU/memory usage, is missing | `grep memory /proc/cgroups` (last column 1) |
| **Release 0.5.0 deployed** | `deploy-energy.sh` and the images of this guide | `sudo sh energy-cluster.sh` shows gateway 0.5.0 |

Nothing else is installed on the device by hand, except where a section below says so (`vcgencmd` on a Pi 5,
a smart plug for a Pi 4).

## 3. How a node is classified

The **energy-probe** DaemonSet (busybox, every node) looks at the host's `/sys` (mounted read-only) every
5 minutes and writes two files:

- `/etc/kubernetes/node-feature-discovery/features.d/energy`: Node Feature Discovery turns it into the node
  labels `feature.node.kubernetes.io/power-source`, `energy-board`, `energy-gpu`, `energy-bmc`;
- `/var/lib/swch-energy/textfile/energy_probe.prom`: the `energy_power_source_info` series.

| Check, in this order | Result |
|---|---|
| `/sys/firmware/devicetree/base/model` starts with `Raspberry Pi 5` | `energy-board=rpi5` |
| … starts with `Raspberry Pi` | `energy-board=rpi` |
| … contains `Jetson` | `energy-board=jetson` |
| `/sys/class/powercap/intel-rapl:0` exists (Intel or AMD only; ARM has no RAPL) | `power-source=rapl` |
| else board is `rpi5` | `power-source=pmic` |
| else board is not `rpi`, and a hwmon chip is `ina3221` or has `power*_input` / `power*_average` | `power-source=hwmon` |
| `/sys/class/ipmi/ipmi0` exists | `energy-bmc=ipmi` |
| a PCI display device with vendor `0x10de` | `energy-gpu=nvidia` (Jetson's GPU is not on PCI: `none`) |
| `/etc/swch-energy/power-source` on the host has a value | that value overrides `power-source` |

The labels decide what lands on the node:

| DaemonSet | Runs on nodes labelled |
|---|---|
| energy-probe, node-exporter | every node |
| pi5-pmic | `power-source=pmic` and `kubernetes.io/arch=arm64` |
| ipmi-exporter | `energy-bmc=ipmi` |
| nvidia-gpu-exporter | `energy-gpu=nvidia` |
| powerjoular | `power-source=none` and `energy-board=rpi` |
| swch-vm-power | `power-source=none` and `energy-board=none` |

## 4. Raspberry Pi 5: measured, PMIC rails

**What it is.** The Pi 5 has its own power management chip (PMIC) with ADCs on each supply rail. The firmware
tool `vcgencmd pmic_read_adc` prints the current and voltage of every rail.

**What runs.** `pi5-pmic` (busybox, privileged for `/dev/vcio`, host root mounted read-only) runs the host's
`vcgencmd` through `chroot` every 5 s and copies each line:

```
VDD_CORE_A current(7)=1.95000000A   ->  pi_pmic_rail_amps{rail="VDD_CORE"} 1.95000000
VDD_CORE_V volt(15)=0.72000000V     ->  pi_pmic_rail_volts{rail="VDD_CORE"} 0.72000000
```

No arithmetic: only the unit letter moves into the metric name. node-exporter's textfile collector publishes
`pi5_pmic.prom`; the gateway serves it under `/energy/metrics` with `quality="measured"`.

**What is calculated, and where.** Nothing in the cluster. Power per rail is `volts × amps`, and board power is the
sum of the rails; EMS (or whoever reads the data) does that. The sum of PMIC rails is the power inside the board,
not wall power: power-supply losses and USB devices are outside it. Use a smart plug for wall power.

**Needs.** `vcgencmd` at `/usr/bin/vcgencmd` on the host (Raspberry Pi OS has it). On another OS, install it or
set `VCGENCMD` in the DaemonSet. Firmware recent enough to support `pmic_read_adc`.

**Check on the Pi.**
```bash
cat /proc/device-tree/model; echo
vcgencmd pmic_read_adc | head
cat /var/lib/swch-energy/textfile/pi5_pmic.prom | head
```

## 5. NVIDIA Jetson: measured, INA3221 rails

**What it is.** Jetson modules carry INA3221 monitors (three channels each) on their supply rails. The kernel
driver exposes them as hwmon: `inN_input` (mV), `currN_input` (mA), and labels per channel.

**What runs.** node-exporter's hwmon collector reads them; nothing Jetson-specific is installed. The values are
published as `node_hwmon_in_volts` and `node_hwmon_curr_amps` with `chip` and `sensor` labels, and the rail names
from `node_hwmon_sensor_label`. node-exporter converts mV/mA to V/A; there is no other change.

**What is calculated.** Nothing in the cluster. Rail power is `V × A`; the input rail (on many modules `VDD_IN`)
is the whole module. EMS computes it.

**Needs.** JetPack/L4T kernel with the `ina3221` driver (default). The rail names differ between Jetson modules
and still have to be checked on our hardware.

**Check on the Jetson.**
```bash
cat /proc/device-tree/model; echo
grep -H . /sys/class/hwmon/hwmon*/name
for d in /sys/class/hwmon/hwmon*; do grep -q ina3221 $d/name && grep -H . $d/in*_label $d/in*_input $d/curr*_input; done
```

## 6. Raspberry Pi 4 and older: smart plug (measured) or PowerJoular (estimated)

These boards have **no** power sensor, so there are two options. Use both if you want a check of the model
against the plug.

### 6.1 Smart plug: measured

A Shelly or Tasmota plug between the power supply and the wall. The gateway reads the plug's own HTTP API every
time `/energy/plugs` is called; the plug must be reachable from the gateway pod.

| Plug | Request | Fields copied unchanged |
|---|---|---|
| Shelly Gen2 | `/rpc/Switch.GetStatus?id=<channel>` | `apower` (W), `voltage` (V), `current` (A), `aenergy.total` (Wh) |
| Shelly Gen1 | `/status` | `meters[n].power` (W), `meters[n].total` (Wmin) |
| Tasmota | `/cm?cmnd=Status%2010` | `ENERGY.Power` (W), `Voltage` (V), `Current` (A), `Total` (kWh) |

Configure it once per plug:
```bash
sudo k3s kubectl -n swch-energy edit configmap swch-energy-plugs
#   plugs:
#     - {id: plug-pi4-01, node: pi4-01, url: http://192.168.10.50, kind: shelly-gen2, channel: 0}
```
Result: `smartplug_power_watts{plug="plug-pi4-01"}` for node `pi4-01`, `quality="measured"`. This is wall power:
board, power supply and anything else on that socket.

### 6.2 PowerJoular: estimated

**What it is.** [PowerJoular](https://github.com/joular/powerjoular) (GPL-3.0) monitors power on PCs, servers
and single-board computers. For boards without a sensor it uses research-based regression power models that turn
CPU utilisation into power, one model per board model. It supports Raspberry Pi 5B, 400, 4B, 3B+, 3B, 2B, 1B+, 1B
and Zero W, and the Asus Tinker Board. Each model was trained on one revision of its board, where it is most
accurate.

**What runs.** The `powerjoular` DaemonSet on nodes labelled `power-source=none`, `energy-board=rpi`. Image
`ghcr.io/georgegeorgakakos/powerjoular-sidecar:0.5.0` (linux/arm64), built by the release workflow from source:
PowerJoular 2.0.0, Joular Core 0.1.1 and CPU Load 0.1.0 (the versions PowerJoular 2.0.0 declares).

1. PowerJoular reads `/proc/device-tree/model` once, to pick the model for this Pi. The pod runs **privileged**
   only because the container runtime hides `/sys/firmware` (where `/proc/device-tree` points) from normal
   containers.
2. Every second it reads the CPU load from `/proc/stat`, applies the model and rewrites one line
   (`-o`, no header): `Timestamp,CPU Usage,Total Power,CPU Power,GPU Power`.
3. Every 5 s the sidecar copies that line into `powerjoular.prom`: `powerjoular_total_power_watts`,
   `powerjoular_cpu_power_watts` and `powerjoular_cpu_usage` (0–1). No arithmetic.
4. The gateway serves these only through `/energy/estimates` (`ENERGY_DERIVED=true`), unchanged, with
   `quality="estimated"`, `method="powerjoular"`. Raspberry Pi nodes are never given a CCF estimate.

**What is calculated.** Only PowerJoular's model, inside PowerJoular. Neither the sidecar nor the gateway changes
the value.

**Limits.** It estimates the board's power from CPU load only: USB devices, the power supply and network or disk
activity that does not show as CPU load are not in it. It does not know which revision of the board it runs on.
Energy over time is not integrated (EMS can sum `W × Δt`).

**Check on the Pi.**
```bash
cat /proc/device-tree/model; echo; uname -m
cat /var/lib/swch-energy/textfile/powerjoular.prom
sudo k3s kubectl -n swch-energy logs ds/powerjoular --tail=20     # on the server
```

## 7. ARM servers and ARM cloud VMs

### 7.1 Bare-metal ARM server

ARM processors have **no RAPL**. Measured power comes from the BMC or from hwmon:

- **BMC**: most ARM servers have one. The probe labels `energy-bmc=ipmi` when `/dev/ipmi0` exists (load
  `ipmi_si` and `ipmi_devintf` if it does not), and `ipmi-exporter` (arm64 image) publishes
  `ipmi_dcmi_power_consumption_watts`, the whole server at the wall side of its power supplies. Measured.
- **hwmon**: some platforms expose power sensors (`power*_input`) through hwmon. The probe then labels
  `power-source=hwmon` and node-exporter publishes them. Measured.
- **Neither**: the node is labelled `power-source=none` and handled as in 7.2.

### 7.2 ARM node without a sensor, and ARM cloud VMs

This covers AWS Graviton instances, the Ampere Altra VMs of Azure, Google Cloud and Oracle Cloud, and ARM bare
metal without BMC or hwmon power.

**swch-vm-power runs there** (`power-source=none`, `energy-board=none`), but on ARM it normally **writes no power
value**:

- ARM Linux has no `model name` in `/proc/cpuinfo`, only the core's implementer and part number.
  swch-vm-power names the core (e.g. `ARM Neoverse-N1 (implementer 0x41, part 0xd0c)`), but that is a CPU core,
  not a server CPU it can look up (no cores, threads, TDP or sockets).
- Cloud Energy's training data has 489 servers: 300 Intel, 182 AMD, **6 Ampere Altra** and **1 NVIDIA Grace**,
  and no AWS Graviton. A model for an ARM host is mostly learned from x86 servers.

So it reports `cloud_energy_info{status="needs-host-spec"}` and the gateway uses the **CCF fallback with ARM
coefficients**:

```
u = CPU usage (millicores) ÷ (vCPUs × 1000)
P = vCPUs × (0.4743 + u × (1.6930 − 0.4743)) + memory_GB × 0.392
```

- 0.4743 / 1.6930 W per vCPU is CCF's **Graviton / Graviton2** row (`coefficients-aws-use.csv` in
  cloud-carbon-coefficients). CCF gives it exactly the same values as AMD EPYC 2nd Gen: there were no ARM servers
  behind it, so it is a proxy, not an ARM measurement.
- CCF has no ARM row for Azure or GCP, so the same coefficients are used for every ARM node. The node's
  architecture comes from `status.nodeInfo.architecture` (or the `kubernetes.io/arch` label).
- Each sample is labelled `arch="arm64"` and `coefficients="arm-graviton"`; `ENERGY_CCF_MIN_WATTS` /
  `ENERGY_CCF_MAX_WATTS` on the gateway override them (`coefficients="override"`).

Worked example: 4 vCPUs, 8 GiB (8.59 GB), 50 % load →
`4 × (0.4743 + 0.5 × 1.2187) = 4.335 W` + `8.59 × 0.392 = 3.367 W` = **7.702 W**
(the same VM on x86 with AWS averages: 11.847 W).

**Cloud Energy on ARM anyway.** If you know the host (Ampere-based VMs), describe it in
`swch-vm-power-hosts` and swch-vm-power runs the model:

```yaml
nodes:
  arm-worker-1: {make: ampere, chips: 1, cores: 80, threads: 80, tdp: 210, freq_mhz: 3000, release_year: 2021}
```

Treat the result as low-confidence (7 ARM servers in the training data). For AWS Graviton, CCF is the better
documented choice.

**Check on the node.**
```bash
uname -m
grep -E "CPU implementer|CPU part" /proc/cpuinfo | sort -u
sudo k3s kubectl -n swch-energy logs ds/swch-vm-power | grep -E "not found|ARM host|not identified"   # on the server
```

## 8. What is passed through and what is calculated

| Node | In the cluster | Calculated by | Left to EMS |
|---|---|---|---|
| Pi 5 | rail V and A, copied | nothing | `V × A` per rail, sum of rails, energy over time |
| Jetson | rail V and A (node-exporter mV→V, mA→A) | nothing | `V × A`, energy over time |
| Pi 4, plug | W and Wh/Wmin/kWh as the plug reports | nothing | unit conversion of the energy counter |
| Pi 4, PowerJoular | W from PowerJoular's model | PowerJoular | energy over time |
| ARM, BMC | W from the BMC | nothing | energy over time |
| ARM, no sensor / ARM VM | W from the CCF formula | gateway | energy over time |
| ARM with host description | W and J from Cloud Energy × VM share | swch-vm-power | — |

## 9. Deploy and check

Same command as for any cluster, on the k3s server:

```bash
sudo bash deploy-energy.sh                   # native layer, estimates, swch-vm-power, PowerJoular on Pi 4 nodes
sudo POWERJOULAR=off bash deploy-energy.sh   # Pi 4 nodes only with smart plugs
sudo HOSTS_FILE=hosts.yaml bash deploy-energy.sh   # with host descriptions (ARM / masked CPUs)
```

Its last step prints one line per node, for example:

```
  ✓ pi5-01: measured (pmic)
  ✓ jetson-01: measured (hwmon)
  ✓ pi4-01: estimated, powerjoular = 3.200 W (rpi)
  ✓ arm-vm-1: estimated, ccf-linear = 7.702 W (needs-host-spec; coefficients arm-graviton)
```

On a device: `sudo sh energy-host.sh` lists every native reading and the textfile metrics of that node.
For the whole cluster: `sudo sh energy-cluster.sh`.

## 10. Limits and what is still to verify on hardware

| Item | Status |
|---|---|
| Pi 5 `pmic_read_adc` through `chroot` in the pod | written, not yet run on a Pi 5 |
| Jetson rail names per module | to check on our modules |
| PowerJoular image | built by CI (amd64, compile check) and release (arm64); not yet run on a Pi 4 |
| IPMI in-band on ARM servers | to check per server |
| 32-bit (armhf) Raspberry Pi OS | not supported (no armhf images) |
| ARM estimates | CCF ARM coefficients are a proxy (EPYC 2nd Gen values); Cloud Energy has 7 ARM servers |
| Netdata on devices | detected and read when present (Jetson, hwmon, IPMI collectors); no Pi 5 PMIC collector in Netdata; see [energy-e2e.md §7](energy-e2e.md#7-netdata) |
| PMIC rail sum vs wall power | the PMIC does not see power-supply losses or USB devices |

## Sources

- PowerJoular (supported boards, CSV format, build): https://github.com/joular/powerjoular
- Cloud Carbon Footprint coefficients (`output/coefficients-aws-use.csv`, Graviton row): https://github.com/cloud-carbon-footprint/cloud-carbon-coefficients
- Cloud Carbon Footprint methodology: https://www.cloudcarbonfootprint.org/docs/methodology/
- Cloud Energy and its SPECpower data: https://github.com/green-coding-solutions/cloud-energy, https://github.com/green-coding-solutions/spec-power-data
- k3s requirements on Raspberry Pi (memory cgroup): https://docs.k3s.io/installation/requirements
- Shelly Gen2 Switch API: https://shelly-api-docs.shelly.cloud/gen2/ComponentsAndServices/Switch
- Tasmota commands (`Status 10`): https://tasmota.github.io/docs/Commands/
