# Energy estimates: what is calculated, how, and why there is no native reading on VMs

This page covers the **derived** layer of the energy stack: `GET /energy/estimates` on the gateway and the
`energy-estimates` collector in the EMS sidecar. Everything else in the energy stack (RAPL, hwmon, Pi 5 PMIC,
BMC, GPU, smart plugs) is a **native** reading that the gateway passes through unchanged; see
[energy/README.md](../energy/README.md) and [metrics-raw-and-calculated.md](metrics-raw-and-calculated.md).

| | Native layer | Derived layer (this page) |
|---|---|---|
| Endpoint | `/energy/metrics`, `/energy/plugs` | `/energy/estimates` |
| Who computes the number | the hardware (RAPL counter, sensor, BMC, plug) | **VMs:** the Cloud Energy model in the `swch-vm-power` DaemonSet, else the gateway's CCF model · **Pi 4 and older:** PowerJoular |
| Label | `quality="measured"` | `quality="estimated"`, `method="cloud-energy-xgboost"`, `"ccf-linear"` or `"powerjoular"` |
| Default | on | **off**: `ENERGY_DERIVED=true` on the gateway, and enable the `energy-estimates` collector in the UI |
| Nodes covered | nodes with a power source | **only** nodes with no native source (`has_native_power=false`) |

A node never gets both: if any native source exists, the node is left out of the estimates.

Which method a node without a native source gets:

| Node | Method | Section |
|---|---|---|
| VM (or any machine without a sensor), `swch-vm-power` running and the host CPU identified | `cloud-energy-xgboost` | 2 |
| VM, `swch-vm-power` not installed, or host CPU not identified (`status="needs-host-spec"`) | `ccf-linear` (fallback) | 3 |
| Raspberry Pi 4 and older with the PowerJoular DaemonSet | `powerjoular` | 3.6 |

---

## 1. Why a cloud VM has no native power reading

A VM runs on a physical server it shares with other VMs. Every native source in this stack belongs to that
physical server, not to the VM:

| Source | Where it lives | Why the VM cannot use it |
|---|---|---|
| RAPL (`/sys/class/powercap/intel-rapl:*`) | model-specific registers of the physical CPU socket | KVM, Xen, Hyper-V and AWS Nitro do not pass RAPL to guests. Even if they did, the counter covers the whole socket, i.e. every tenant on it. Reading another tenant's power is a side channel (PLATYPUS, CVE-2020-8694/8695), which is why providers keep it hidden and Linux made `energy_uj` root-only. |
| hwmon / INA sensors | chips on the physical board | not emulated by the hypervisor |
| BMC / IPMI DCMI | baseboard management controller of the server | belongs to the operator; no `/dev/ipmi0` inside the guest |
| NVML (GPU) | physical GPU | only with GPU passthrough (then it **is** native and works) |
| Smart plug | wall socket of the server | the tenant has no socket |

What the VM does see is CPU time, memory size and load, so the only thing it can produce on its own is a
model: power as a function of those. That is exactly what the derived layer is. On epm-server (host A) the
probe confirms it: `cpu flags: hypervisor`, no powercap, no hwmon, no `/dev/ipmi0`, so it is labelled
`power-source=none` and its only native series is `energy_power_source_info{source="none"} 1`, which states
that there is no sensor.

Two exceptions give real numbers on cloud nodes:

* **Bare-metal cloud instances** (for example AWS `*.metal`): the node is the whole server, RAPL and often the
  BMC are visible, and the native layer works unchanged.
* **The hypervisor operator helps** (OpenStack / KVM clouds you or a partner run): Scaphandre on the host
  measures RAPL and hands each VM its share. See section 6.

---

## 2. The Cloud Energy model (`method="cloud-energy-xgboost"`, most accurate)

**What it is.** [Cloud Energy](https://github.com/green-coding-solutions/cloud-energy) by Green Coding
(MIT licence) is an XGBoost regression trained on the published SPECpower_ssj2008 results: about 490
servers measured at the wall at 0, 10, ..., 100 % load. Given a server's CPU description it predicts that
server's wall power at every load level. Gradient-boosted models of this kind are the most accurate
utilisation-based estimators in the published comparisons: ESAVE (the same approach on SPECpower data)
reports 9.78 % mean absolute percentage error on bare-metal servers, and a 2024 SPEC/ICPE study of per-job
power prediction found XGBoost and Random Forest at 7–9 % error where linear models reached up to 25 %.
In this stack it replaces the CCF model for nodes in VMs. Inside a VM the error is larger than those
bare-metal figures, for the reasons in 2.4; no study has validated it there.

**What `swch-vm-power` adds.** Cloud Energy describes a *machine*. Inside a VM, `lscpu` describes the VM
(4 vCPUs), not the server it runs on, so Cloud Energy's own `--auto` would model a tiny 4-thread server.
`swch-vm-power` (`energy/derived/21-vm-power.yaml`, image `ghcr.io/georgegeorgakakos/swch-vm-power`, code
`energy/derived/images/vm-power/vm_power.py`) describes the host instead and uses Cloud Energy's documented
`vhost-ratio` to take the VM's share. The model code and training data are used unchanged, pinned to
Cloud Energy commit `6ad25fd` and spec-power-data commit `9c02635`.

### 2.1 Steps

| # | Step | Source of the value |
|---|---|---|
| 1 | **Host CPU.** Read `model name` from `/proc/cpuinfo`. Most hypervisors show the physical CPU, e.g. `Intel(R) Xeon(R) Gold 6230R CPU @ 2.10GHz`. | the VM's `/proc/cpuinfo` |
| 2 | **Host specs.** Look the name up in Cloud Energy's CPU data: Intel spec sheet (cores, base clock, TDP, launch quarter), AMD server sheet (cores, threads, base clock, TDP, socket count), then the SPECpower results for older parts. Threads = 2 × cores unless the part has no Hyper-Threading. **Sockets: 2**, or 1 for single-socket parts (Xeon E/W, EPYC …P, EPYC 4004). | `spec-power-data/cpu-spec-sheets`, `data/spec_data_cleaned.csv` |
| 3 | **Override.** Anything set for this node in ConfigMap `swch-vm-power-hosts` wins (CPU name, chips, cores, threads, TDP, clock, year, host RAM, or the ratio itself). | you |
| 4 | **Model.** Train Cloud Energy's XGBoost on the SPECpower data restricted to hosts with the same socket count, with the host's features (`HW_CPUFreq`, `CPUThreads`, `CPUCores`, `TDP`, `Hardware_Availability_Year`, `CPUMake`, `HW_MemAmountGB` if given), and predict host power at 0, 10, ..., 100 % load. Once, at start (a few seconds). | Cloud Energy `train_model`, `infer_predictions` |
| 5 | **vhost ratio** = vCPUs of the VM / hardware threads of the host. | `/proc/cpuinfo` count, step 2 |
| 6 | **Load**, every 10 s: `u = Δ(user+nice+system+irq+softirq) / Δ(that + idle + iowait)` over the VM's vCPUs. Steal time (CPU taken by other tenants) is left out. | the VM's `/proc/stat` |
| 7 | **Power** = host power at load `u` (linear between the two nearest 10 % points, as Cloud Energy does) × vhost ratio. | — |
| 8 | **Energy** = power × elapsed time, summed since the exporter started. | — |

If step 1–3 cannot name the host (a masked name such as `Intel(R) Xeon(R) Processor`, `QEMU Virtual CPU`,
`Common KVM processor`, or a cloud-only SKU such as Xeon Platinum 8259CL or EPYC 7R13 that is not in the
data) and no override is set, **no power value is written**: only `cloud_energy_info{status="needs-host-spec"}`,
and the gateway uses the CCF fallback for that node. Guessing the host would make the number look more
accurate than it is.

### 2.2 Output (node_exporter textfile → gateway → EMS)

| Metric | Unit | Meaning |
|---|---|---|
| `cloud_energy_power_watts` | W | this VM's power (host power × vhost ratio) |
| `cloud_energy_host_power_watts` | W | the whole host at the same load |
| `cloud_energy_joules_total` | J | energy since the exporter started (counter) |
| `cloud_energy_cpu_utilization_ratio` | 0–1 | the load used |
| `cloud_energy_vhost_ratio` | 0–1 | vCPUs / host threads |
| `cloud_energy_info{…} 1` | — | every input: `host_cpu`, `host_source` (`spec-sheet`, `override`, `spec-sheet+override`, `unmatched`), `chips`, `cores`, `threads`, `tdp`, `freq_mhz`, `release_year`, `vcpus`, `vhost_ratio`, `status`, `cloud_energy_commit` |

The gateway passes these through unchanged in `/energy/estimates` with `quality="estimated"`,
`method="cloud-energy-xgboost"`, and then skips CCF for that node.

### 2.3 Worked example

VM with 4 vCPUs on a host with `Intel(R) Xeon(R) Gold 6230R CPU @ 2.10GHz`:

```
spec sheet      Xeon Gold 6230R: 26 cores, 2.10 GHz base, 150 W TDP, Q1'20  -> 2 sockets assumed
host            52 cores, 104 threads, TDP 150 W/chip, 2100 MHz, 2020, intel
vhost ratio     4 / 104 = 0.0385
model           P_host(u) at u = 0, 10, ..., 100 %  (from the XGBoost model, logged at start)
load            u = 15 %   ->  P_host(15 %) = P_host(10 %) + 0.5 × (P_host(20 %) − P_host(10 %))
VM power        P_host(15 %) × 0.0385
```

The log line `host power curve (W at % load): {...}` at start shows the 11 predicted points, so every
value can be recomputed by hand.

### 2.4 Assumptions and limits (what makes it an estimate)

* **The host runs at the VM's load.** Cloud Energy assumes "a linear fraction of the load" in shared
  environments: the host's power at the VM's own utilisation, times the VM's share. The real host load
  depends on the other tenants, which a guest cannot see. This is the main error source.
* **Host idle power is shared by vCPU count.** The VM is charged its vCPU share of the host's idle power.
  Kepler's team notes the same limit for any guest-side model.
* **Sockets.** 2 unless the part is single-socket; set `chips` when you know the host.
* **Memory, disks, network, GPU** are only in the model as far as they were in the SPECpower servers.
  Memory-heavy workloads, ARM hosts (few in the data) and GPU hosts are weaker.
* **SPECpower servers are tuned for the benchmark,** so Cloud Energy's authors expect it to under-estimate
  rather than over-estimate.
* **No PUE.** Power at the server, not the facility.

## 3. The CCF fallback (`method="ccf-linear"`)

Used for a VM node only when `swch-vm-power` is not installed or has not identified the host.

Source code: `src/swch_metrics/gateway/energy.py` (`ccf_estimate`, `estimates`) and
`src/swch_metrics/gateway/app.py` (`energy_estimates`). Model: Cloud Carbon Footprint (CCF) compute and
memory coefficients, which come from the SPECpower database.

### 3.1 Formula

```
u      = cpu_millicores / (vcpus × 1000)            clamped to [0, 1]
P_cpu  = vcpus × ( W_min + u × (W_max − W_min) )
P_mem  = memory_GB × W_per_GB
P      = P_cpu + P_mem                               → energy_estimated_power_watts (W, rounded to 3 decimals)
```

### 3.2 Inputs, exactly where each comes from

| Symbol | Value used | Read from | Notes |
|---|---|---|---|
| `vcpus` | node CPU **capacity** in cores | `GET /api/v1/nodes` → `status.capacity.cpu` | capacity, not allocatable: the VM's whole vCPU count |
| `cpu_millicores` | current node CPU usage | metrics-server `GET /apis/metrics.k8s.io/v1beta1/nodes` → `usage.cpu` | a short average over metrics-server's scrape window; converted to millicores (`n`/1e6, `u`/1e3, `m`, cores×1000) |
| `u` | `cpu_millicores / (vcpus × 1000)` | computed | 0.0 = idle, 1.0 = all vCPUs busy |
| `memory_GB` | node memory **capacity** in decimal GB | `status.capacity.memory` → bytes / 1e9 | the full RAM size, not memory in use (CCF treats DRAM power as constant) |
| `W_min`, `W_max` | W per vCPU at 0 % and 100 % load | table below, by provider | per vCPU = per hardware thread |
| `W_per_GB` | 0.392 W/GB | CCF memory coefficient | |
| provider | the scheme of `spec.providerID` (`aws://…` → `aws`) | node object | **k3s nodes have `k3s://<node>`, so provider = `k3s`, which is not in the table → AWS averages are used** |

### 3.3 Coefficients

| Provider key | `W_min` (W/vCPU) | `W_max` (W/vCPU) | CCF basis |
|---|---|---|---|
| `aws` (also the fallback for any unknown provider, incl. `k3s`) | 0.74 | 3.50 | average over AWS micro-architectures |
| `azure` | 0.78 | 3.76 | average over Azure micro-architectures |
| `gce`, `gcp` | 0.71 | 4.26 | median over GCP micro-architectures |
| `arm-graviton`: every ARM node (`kubernetes.io/arch` arm64/arm), any provider | 0.4743 | 1.6930 | CCF's Graviton/Graviton2 row (`coefficients-aws-use.csv`); CCF gives it the same values as AMD EPYC 2nd Gen and has no ARM row for Azure or GCP |
| memory, all providers | 0.392 W/GB | | |

Override them per gateway when you know the hardware under your VMs (e.g. the CPU model of the OpenStack
compute nodes; take its row from CCF Appendix II / SPECpower):

```bash
sudo k3s kubectl -n swarm-system set env deploy/swch-metrics-gateway \
  ENERGY_CCF_MIN_WATTS=0.64 ENERGY_CCF_MAX_WATTS=4.05 ENERGY_CCF_MEMORY_W_PER_GB=0.392   # e.g. Skylake
```

The overrides apply to every node of that gateway. The values in use are returned with each sample
(`inputs.min_w_per_vcpu`, `max_w_per_vcpu`, `memory_w_per_gb`, `coefficients`), and the sample is labelled
`arch` and `coefficients` (`aws`, `azure`, `gcp`, `arm-graviton` or `override`).

### 3.4 Worked example

A 4-vCPU VM with 16 GiB RAM (`capacity.memory: 16Gi` = 17 179 869 184 B = 17.18 GB), using 600m CPU,
provider `k3s` (→ AWS coefficients):

```
u      = 600 / (4 × 1000)                 = 0.15
P_cpu  = 4 × (0.74 + 0.15 × (3.50 − 0.74)) = 4 × 1.154 = 4.616 W
P_mem  = 17.18 × 0.392                      = 6.735 W
P      = 4.616 + 6.735                      = 11.351 W
```

Range for this VM: 9.695 W idle (u = 0) to 20.735 W at full load (u = 1). Note that at low load the memory
term is larger than the CPU term.

### 3.5 What the gateway returns

```json
{
  "enabled": true,
  "nodes_without_native_power": ["epm-server"],
  "samples": [{
    "node": "epm-server", "exporter": "gateway",
    "name": "energy_estimated_power_watts", "labels": {"provider": "k3s"},
    "value": 11.351, "type": "gauge", "unit": "W",
    "quality": "estimated", "method": "ccf-linear",
    "inputs": {"vcpus": 4.0, "cpu_utilization": 0.15, "memory_gb": 17.18,
               "min_w_per_vcpu": 0.74, "max_w_per_vcpu": 3.5, "memory_w_per_gb": 0.392}
  }]
}
```

`?format=prometheus` gives the same as one line:
`energy_estimated_power_watts{node="epm-server",provider="k3s",quality="estimated",method="ccf-linear",…} 11.351`.

A node is skipped (no sample, no error) when metrics-server has no usage for it or its capacity has no CPU.
If `ENERGY_DERIVED` is not `true`, the endpoint answers **409**.

### 3.6 Raspberry Pi 4 and older (`method="powerjoular"`)

Raspberry Pi, Jetson and ARM nodes in detail (what runs, prerequisites, ARM coefficients): [energy-devices-and-arm.md](energy-devices-and-arm.md).

Nodes labelled `energy-board=rpi` (Pi without a PMIC) are not given a CCF value. If the optional PowerJoular
DaemonSet (`energy/derived/20-powerjoular.yaml`) runs there, its `powerjoular_*` series (PowerJoular's own
regression model for that Pi model) are passed through with `quality="estimated"`, `method="powerjoular"`. The
gateway does not change those numbers.

### 3.7 What the estimate does not include

* **No energy total.** The gateway returns power (W) at the moment of the request. Energy over a period is
  `E ≈ Σ P × Δt` over the samples the sidecar stores; the gateway does not integrate it.
* **No PUE** (data-centre cooling and losses) and **no embodied emissions**. Multiply by the site's PUE
  yourself if you need facility energy.
* **No hypervisor overhead, disk, network or GPU.** CCF has separate coefficients for storage and network,
  which are not applied here.
* **No per-pod split.** It is a node value.
* **No error bar.** The model cannot be checked from inside the VM. Typical error for SPECpower-based linear
  models is tens of percent; treat it as an order of magnitude and for comparing nodes and trends, not as a
  meter reading.

---

## 4. Check it yourself (host with the k3s cluster)

```bash
K="sudo k3s kubectl"; N=epm-server
# inputs
$K get node $N -o jsonpath='{.spec.providerID}{"  cpu="}{.status.capacity.cpu}{"  mem="}{.status.capacity.memory}{"\n"}'
$K get --raw /apis/metrics.k8s.io/v1beta1/nodes/$N | jq -r '.usage'
$K top node $N

# the gateway's result (needs ENERGY_DERIVED=true)
G=http://localhost/swch-metrics; KEY=$(grep ' API_KEY:' hostA-gateway.yaml | awk '{print $2}')
curl -s -H "X-API-Key: $KEY" $G/energy/estimates | jq '.samples[] | {node, value, method, inputs}'

# Cloud Energy (swch-vm-power): what it detected, and its values
$K -n swch-energy logs ds/swch-vm-power | head -20         # host match, overrides, power curve
cat /var/lib/swch-energy/textfile/cloud_energy.prom         # on the node itself
curl -s -H "X-API-Key: $KEY" $G/energy/estimates | jq -c '.samples[] | select(.method=="cloud-energy-xgboost") | {node, name, value, labels}'

# CCF fallback: recompute by hand from the returned inputs (must give the same value)
curl -s -H "X-API-Key: $KEY" $G/energy/estimates | jq '.samples[] | select(.method=="ccf-linear") | .inputs as $i
  | {node, gateway: .value,
     by_hand: (($i.vcpus * ($i.min_w_per_vcpu + $i.cpu_utilization * ($i.max_w_per_vcpu - $i.min_w_per_vcpu))
               + $i.memory_gb * $i.memory_w_per_gb) * 1000 | round / 1000)}'
```

On host B (EMS), the `energy-estimates` collector (60 s, off by default) stores the same samples; enable it
under **Collectors** and check with `sh energy-ui.sh`.

---

## 5. Turn it on

```bash
# 1. gateway (any cluster): enable the derived layer; gateway 0.5.0 or newer for Cloud Energy
sudo k3s kubectl -n swarm-system set env deploy/swch-metrics-gateway ENERGY_DERIVED=true
sudo k3s kubectl -n swarm-system rollout status deploy/swch-metrics-gateway

# 2. Cloud Energy on every node without a sensor (needs energy/manifests applied: namespace, probe labels)
sudo k3s kubectl apply -f https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/main/energy/derived/21-vm-power.yaml
sudo k3s kubectl -n swch-energy rollout status ds/swch-vm-power
sudo k3s kubectl -n swch-energy logs ds/swch-vm-power | head -20
#    "host not identified" in the log -> describe the host, then restart:
sudo k3s kubectl -n swch-energy edit configmap swch-vm-power-hosts
sudo k3s kubectl -n swch-energy rollout restart ds/swch-vm-power

# 3. host B: UI → Collectors → energy-estimates → enable
```

Off again: `ENERGY_DERIVED=false` (or `set env … ENERGY_DERIVED-`).

---

## 6. Ready-made tools instead of (or next to) the CCF model

Researched December 2026. None of them gives a *measured* value inside a public-cloud VM; that is not possible
for the reasons in section 1. They differ in what they need and how good the model is.

| Tool | What it gives inside a VM | Needs | Fits this stack | Verdict |
|---|---|---|---|---|
| **Scaphandre, qemu exporter** ([docs](https://hubblo-org.github.io/scaphandre/book/how-to_guides/propagate-metrics-hypervisor-to-vm_qemu-kvm.html)) | the VM's share of the host's **RAPL-measured** power, read in the guest as if it were a powercap tree | Qemu/KVM only; `scaphandre qemu` on every hypervisor host, a tmpfs per VM, virtiofs share into the VM (QEMU ≥ 5.0, libvirt ≥ 6.2). OpenStack Nova has a spec for it (`hw:power_metrics`) | yes: a DaemonSet with the virtiofs mount running `scaphandre --vm prometheus`, labelled `power-source=scaphandre-vm`, passed through by the gateway | **Best option where the cloud operator cooperates.** It is measured at the host and attributed to the VM by CPU time, so it should be labelled `quality="attributed"`, not `measured`. |
| **Green Coding Cloud Energy** ([github](https://github.com/green-coding-solutions/cloud-energy)) | power (W) from CPU utilisation, XGBoost model trained on SPECpower; optional CPU model, TDP, cores, RAM make it more accurate | runs as a process in the VM (MIT licence) | **built in:** `swch-vm-power` DaemonSet (section 2) | **Best in-VM estimator; used here.** Needs the host's CPU, which `swch-vm-power` supplies. |
| **BoaviztAPI** ([github](https://github.com/Boavizta/boaviztapi)) | average power (`avg_power`) and impacts for a cloud instance type and a load profile (`time_workload`), from a bottom-up hardware model | self-hosted API (Docker); the instance type, or a custom server description for private clouds | yes: gateway or a small DaemonSet asks it per node (`method="boavizta"`) | Good when nodes are known instance types; also gives embodied impacts. No error margins yet. |
| **Boavizta cloud-scanner** ([docs](https://boavizta.github.io/cloud-scanner/)) | the same, per EC2 instance, as Prometheus/OpenMetrics | AWS account access (inventory + CloudWatch CPU) | partly | **AWS only.** Not usable for OpenStack or Azure VMs. |
| **Kepler** ([CNCF, June 2026](https://www.cncf.io/blog/2026/06/30/kepler-re-architected-improved-power-accuracy-and-a-community-call-to-action/)) | on bare metal: RAPL-based node and pod power. In VMs: needs a trained model | eBPF / privileged DaemonSet | not for VMs today | The re-architected Kepler (v0.10+) targets bare metal first; the VM estimation model is listed as future work and the old Model Server is not compatible with v0.10+. Red Hat marks its VM estimator as experimental. |
| **Cloud Carbon Footprint** (the tool) | monthly energy and CO₂ per account from billing data | cloud billing exports | no (not live, not per node) | The source of our coefficients; useful for monthly reports, not for monitoring. |
| **GreenKube** ([docs](https://greenkubecloud.github.io/GreenKube)) | pod/namespace energy and CO₂ in Kubernetes, CCF-based, adds coefficients for more providers (e.g. OVHcloud, Scaleway) | Prometheus | no (needs Prometheus) | Same model family as ours, with a wider coefficient table. |
| **Provider dashboards** (AWS Customer Carbon Footprint Tool, Azure Emissions Impact Dashboard, GCP Carbon Footprint) | monthly totals per account/project | provider account | no | Reporting only. |

### Recommendation for Swarmchestrate clusters (mostly cloud VMs)

1. **Install `swch-vm-power` on every VM cluster** (section 5). It is the most accurate estimate a guest
   can make. Check its log once per cluster: where the host CPU is masked or a cloud-only SKU, put the host
   description in `swch-vm-power-hosts` (the cloud operator or the instance-type documentation has it).
2. **Keep `ccf-linear` as the fallback.** It needs nothing but metrics-server and covers nodes the model
   cannot describe. Set `ENERGY_CCF_MIN/MAX_WATTS` to the underlying CPU when you know it.
3. **Ask the operators of the research cloud(s) about Scaphandre on the compute hosts.** It is the only route
   to a value that starts from a real measurement. If they agree, the in-VM side is one more DaemonSet in
   `energy/manifests`.
4. Where a cluster runs on **bare-metal instances**, nothing is needed: the native layer already measures.

---

## Sources

* Cloud Carbon Footprint methodology (coefficients, formula): https://www.cloudcarbonfootprint.org/docs/methodology/
* Scaphandre, propagate metrics from hypervisor to VMs: https://hubblo-org.github.io/scaphandre/book/how-to_guides/propagate-metrics-hypervisor-to-vm_qemu-kvm.html
* OpenStack Nova spec virtiofs-scaphandre: https://specs.openstack.org/openstack/nova-specs/specs/2023.2/approved/virtiofs-scaphandre.html
* Green Coding Cloud Energy: https://github.com/green-coding-solutions/cloud-energy · SPECpower data: https://github.com/green-coding-solutions/spec-power-data
* ESAVE (XGBoost on SPECpower, MAPE 9.78 %): https://arxiv.org/abs/2209.07394
* Per-job power prediction, ML model comparison (ICPE 2024 companion): https://research.spec.org/icpe_proceedings/2024/companion/p181.pdf
* BoaviztAPI: https://github.com/Boavizta/boaviztapi · cloud-scanner limits: https://boavizta.github.io/cloud-scanner/reference/limits.html
* Kepler re-architected (CNCF, 30 June 2026): https://www.cncf.io/blog/2026/06/30/kepler-re-architected-improved-power-accuracy-and-a-community-call-to-action/
* Kepler Model Server compatibility notice: https://sustainable-computing.io/ (model-server-compatibility)
* Red Hat OpenShift power monitoring (VM estimator experimental): https://docs.redhat.com/en/documentation/openshift_container_platform/4.14/html/power_monitoring/power-monitoring-overview
* GreenKube power estimation methodology: https://greenkubecloud.github.io/GreenKube/docs/power_estimation_methodology.html
