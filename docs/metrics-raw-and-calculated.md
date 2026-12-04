# Metrics: raw values, and what is calculated

This page shows, for every metric of a Swarmchestrate k3s cluster:

1. **how to read the raw value yourself**, straight from k3s (no gateway, no sidecar);
2. **the same value through the k3s Metrics Gateway**;
3. **what is calculated, where, and with which formula**: in the gateway, in the EMS sidecar, or
   (for trust) in the OptimusDB sink;
4. **what EMS and the swch-metrics-ui finally show**.

Every number is one of three kinds:

| Kind | Meaning | Example |
|---|---|---|
| **Raw** | Exactly what Kubernetes, the kubelet or the hardware reports | `usageNanoCores: 250000000`, `energy_uj: 123456789` |
| **Converted** | The same value in another unit, no other change | 250000000 n → `250.0` millicores; 134217728 bytes → `128.0` MiB |
| **Calculated** | A new value from a formula over one or more raw values | `cpu_pct = 100 × usage / allocatable`; `bytes/s = Δbytes / Δt` |

Energy is covered in detail in [energy/README.md](../energy/README.md). In short, energy values
are raw by design; only the optional estimates are calculated.

---

## 0. Set up the shell variables once

**On host A (the k3s server)**:

```bash
K="sudo k3s kubectl"                                   # kubectl of k3s
G=http://localhost/swch-metrics                         # gateway through Traefik (or: $K -n swarm-system port-forward svc/swch-metrics-gateway 8000 & G=http://localhost:8000)
KEY=$($K -n swarm-system get secret swch-metrics-gateway-auth -o jsonpath='{.data.API_KEY}' | base64 -d)
gw() { curl -s -H "X-API-Key: $KEY" "$G$1"; }          # usage: gw /nodes/usage | jq
N=$($K get nodes -o jsonpath='{.items[0].metadata.name}')   # a node name, e.g. epm-server
```

**On host B (the EMS host)**:

```bash
UI=http://localhost/swch-metrics-ui                     # or http://193.225.251.34/swch-metrics-ui from anywhere
PW=$(grep ' UI_PASSWORD:' /opt/iccs/Scripts/SetupK3sMetric/hostB-ems.yaml | awk '{print $2}')
ui()     { curl -s -u "admin:$PW" "$UI$1"; }            # GET,  usage: ui /api/samples | jq
ui_post() { curl -s -u "admin:$PW" -X POST "$UI$1"; }   # POST, usage: ui_post /api/collectors/nodes/run | jq
```

`jq` makes the JSON readable (`sudo apt install jq`).

---

## 1. Raw values straight from k3s

These commands bypass the gateway and the sidecar. What you see here is the input to everything else.

### 1.1 metrics-server (CPU and memory now, averaged over about 15 s)

```bash
$K top nodes                                            # human-readable
$K top pods -A
$K get --raw /apis/metrics.k8s.io/v1beta1/nodes | jq    # raw: usage.cpu "1234567890n", usage.memory "4194304Ki"
$K get --raw /apis/metrics.k8s.io/v1beta1/pods  | jq '.items[] | {ns: .metadata.namespace, pod: .metadata.name, containers: [.containers[] | {name, usage}]}'
```

Units as Kubernetes writes them: CPU in nanocores (`n`), microcores (`u`), millicores (`m`) or cores
(no suffix); memory in `Ki`, `Mi`, `Gi` or bytes.

### 1.2 Kubelet Summary API (per pod: CPU, memory, network, disk, volumes)

```bash
$K get --raw /api/v1/nodes/$N/proxy/stats/summary | jq '.node | {cpu, memory, network: .network.interfaces}'
$K get --raw /api/v1/nodes/$N/proxy/stats/summary | jq '.pods[] | {pod: .podRef.name, ns: .podRef.namespace,
     cpu_nanocores: .cpu.usageNanoCores, cpu_core_ns_total: .cpu.usageCoreNanoSeconds,
     mem_working_set_bytes: .memory.workingSetBytes, rx_bytes: .network.rxBytes, tx_bytes: .network.txBytes,
     volumes: [.volume[]? | {name, usedBytes, capacityBytes}]}'
```

`rxBytes`, `txBytes` and `usageCoreNanoSeconds` are **counters** (they only grow); the others are
current values.

### 1.3 cAdvisor, kubelet resource, probes, kubelet (Prometheus text)

```bash
$K get --raw /api/v1/nodes/$N/proxy/metrics/cadvisor | grep -E '^container_cpu_cfs_throttled_periods_total|^container_memory_working_set_bytes' | head
$K get --raw /api/v1/nodes/$N/proxy/metrics/resource | grep -v '^#' | head
$K get --raw /api/v1/nodes/$N/proxy/metrics/probes   | grep -v '^#' | head
$K get --raw /api/v1/nodes/$N/proxy/metrics          | grep -E '^kubelet_running_pods|^kubelet_running_containers'
```

### 1.4 Core API: pod state, requests and limits, restarts, events, nodes

```bash
$K get pods -A -o wide
$K get pods -A -o json | jq '.items[] | {ns: .metadata.namespace, pod: .metadata.name, node: .spec.nodeName,
     phase: .status.phase, restarts: [.status.containerStatuses[]?.restartCount],
     requests: [.spec.containers[].resources.requests], limits: [.spec.containers[].resources.limits]}'
$K get events -A --field-selector type=Warning --sort-by=.lastTimestamp
$K get nodes -o json | jq '.items[] | {node: .metadata.name, allocatable: .status.allocatable, capacity: .status.capacity,
     ready: (.status.conditions[] | select(.type=="Ready") | .status), providerID: .spec.providerID}'
```

### 1.5 API server

```bash
$K get --raw '/livez?verbose'
$K get --raw '/readyz?verbose'
$K get --raw /metrics | grep -E '^apiserver_request_total' | head
```

### 1.6 Custom and external metrics (only if an adapter such as prometheus-adapter or KEDA is installed)

```bash
$K get --raw /apis/custom.metrics.k8s.io/v1beta1   | jq '.resources[].name'
$K get --raw /apis/external.metrics.k8s.io/v1beta1 | jq '.resources[].name'
```

### 1.7 Energy (hardware)

```bash
sudo sh /opt/iccs/Scripts/SetupK3sMetric/energy-host.sh hw    # all native readings of this host, in native units
```

See [energy/README.md → Get the readings](../energy/README.md#get-the-readings) for each source
(RAPL `energy_uj`, hwmon, `vcgencmd pmic_read_adc`, `nvidia-smi`, `ipmitool dcmi power reading`).

---

## 2. The same values through the gateway

The gateway reads the sources of section 1 with its own ServiceAccount and returns them as JSON.
`?format=text` (kubelet / API server) or `?format=prometheus` (energy) returns the original text
unchanged.

| Gateway endpoint | Raw source (section 1) | What the gateway does |
|---|---|---|
| `gw /nodes/usage` | metrics.k8s.io nodes + core API nodes | converts units, **calculates** `cpu_pct`, `memory_pct` |
| `gw /pods/usage` | metrics.k8s.io pods | converts units, **sums** containers per pod |
| `gw /pods/{ns}/{pod}/usage` | metrics.k8s.io one pod | same |
| `gw /pods/stats` | kubelet `/stats/summary` of every node | converts units |
| `gw /nodes/$N/summary` | kubelet `/stats/summary` | none (raw JSON) |
| `gw "/cadvisor?metric=container_cpu_cfs"` | cAdvisor of every node | parses and filters, adds `node`; values unchanged |
| `gw "/nodes/$N/cadvisor?format=text"` | cAdvisor of one node | none (raw text) |
| `gw /nodes/$N/resource`, `/probes`, `/kubelet` | kubelet endpoints | parses and filters; `?format=text` = raw |
| `gw /pods/status` | core API pods | converts requests/limits, **sums** restarts |
| `gw /pods/overview` | `/pods/status` + `/pods/usage` | **calculates** % of request / limit |
| `gw /events` | core API events | reshapes, sorts newest first |
| `gw /nodes` | core API nodes | reshapes (roles, conditions, addresses) |
| `gw /apiserver/metrics`, `/apiserver/health` | API server | parses; health = raw `livez` / `readyz` lines |
| `gw /custom-metrics/...`, `/external-metrics/...` | adapter APIs | none (pass-through) |
| `gw /topology` | core API nodes, kube-system, version, capability probes | builds the topology document, **counts** nodes |
| `gw /energy/metrics`, `/energy/plugs` | energy exporters, Netdata agents (`netdata_*`), smart plugs | filters, adds `node`, `unit`, `quality`; values unchanged |
| `gw /energy/estimates` | metrics-server + node capacity (+ PowerJoular) | **calculates** estimates (only with `ENERGY_DERIVED=true`) |
| `gw "/raw?path=/api/v1/namespaces"` | any read-only API path | none |

Examples:

```bash
gw /nodes/usage | jq
gw /pods/usage | jq '.[0:5]'
gw "/pods/stats?namespace=optimusddc" | jq '.[] | {pod, cpu_millicores, memory_working_set_mib, network_rx_bytes_total}'
gw /pods/overview | jq '.[] | {pod, cpu_pct_of_limit, memory_pct_of_limit, restarts, phase}'
gw "/events?type=Warning" | jq '.[0:10]'
gw "/nodes/$N/cadvisor?format=text" | grep container_memory_working_set_bytes | head
gw /topology | jq '{cluster_id, summary, nodes: [.nodes[] | {name, ready, cloud, energy}]}'
gw /capabilities | jq                                   # which sources answer right now
gw /endpoints | jq '.[] | {id, path, available}'        # full endpoint catalog
```

Interactive API documentation of every endpoint: `$G/docs`.

---

## 3. What the gateway calculates

Code: `src/swch_metrics/gateway/app.py`.

### 3.1 Unit conversions (no change of meaning)

| Input (Kubernetes) | Output | Formula |
|---|---|---|
| CPU `"250000000n"` | `250.0` millicores | nanocores ÷ 10⁶ |
| CPU `"250000u"` | `250.0` millicores | microcores ÷ 10³ |
| CPU `"250m"` | `250.0` millicores | as is |
| CPU `"2"` | `2000.0` millicores | cores × 1000 |
| Memory `"131072Ki"`, `"128Mi"`, `"1Gi"`, `"1G"`, bytes | MiB | bytes ÷ 2²⁰ (Ki = 2¹⁰, Mi = 2²⁰, Gi = 2³⁰; k/M/G = 10³/10⁶/10⁹) |
| kubelet `usageNanoCores` | `cpu_millicores` | ÷ 10⁶ |
| kubelet `usageCoreNanoSeconds` | `cpu_core_seconds_total` | ÷ 10⁹ |
| kubelet `workingSetBytes`, `rssBytes`, `usedBytes`, `capacityBytes` | `…_mib` | ÷ 2²⁰ |

Rounding: millicores to 3 decimals, MiB to 2 decimals, percentages to 1 decimal.

### 3.2 Calculated values

| Endpoint · field | Formula | Notes |
|---|---|---|
| `/nodes/usage` · `cpu_pct` | `100 × cpu_millicores / cpu_allocatable_m` | allocatable = node `status.allocatable.cpu`, not capacity |
| `/nodes/usage` · `memory_pct` | `100 × memory_bytes / memory_allocatable_bytes` | same |
| `/pods/usage` · `cpu_millicores`, `memory_mib` | sum over the pod's containers | metrics-server reports per container |
| `/pods/status` · `restarts` | sum of `restartCount` over the pod's containers | lifetime counter since the pod was created |
| `/pods/overview` · `cpu_request_m`, `cpu_limit_m`, `memory_request_mib`, `memory_limit_mib` | sum over containers, **only if every container sets it**; otherwise `null` | a pod with one unbounded container has no pod-level limit |
| `/pods/overview` · `cpu_pct_of_request`, `cpu_pct_of_limit` | `100 × cpu_millicores / request_or_limit` | `null` if no request / limit |
| `/pods/overview` · `memory_pct_of_request`, `memory_pct_of_limit` | `100 × memory_mib / request_or_limit` | same |
| `/topology` · `summary` | counts: `nodes`, `ready` (condition `Ready=True`), `control_plane`; distinct zones, regions, clouds | `hash` changes only when the document (without timestamp) changes |
| `/energy/estimates` · `energy_estimated_power_watts` | `vCPUs × (min + u × (max − min)) + memory_GB × 0.392`, `u = cpu_millicores / (vCPUs × 1000)` | only for nodes without a native energy source; see [energy-estimates.md](energy-estimates.md) |

Everything not in this table is returned as Kubernetes reports it.

---

## 4. What the EMS sidecar calculates

The sidecar (`swch-metrics-client`) polls the gateway; each **collector** turns one endpoint into
samples. Code: `src/swch_metrics/client/collectors/builtin.py`.

Every sample gets the prefix `swch_k3s_` and the static labels (`swarm_id`, `cluster`, `cloud`,
`region`, `zone`, `gateway`). That is renaming, not calculation.

| Collector (type) | Gateway endpoint | Metrics it sends | Calculation |
|---|---|---|---|
| `nodes` (`node_usage`) | `/nodes/usage` | `node_cpu_millicores`, `node_cpu_pct`, `node_memory_mib`, `node_memory_pct` | none: gateway values |
| `pods` (`pod_usage`) | `/pods/usage` | `pod_cpu_millicores`, `pod_memory_mib` (+ `container_…` with `per_container`) | none |
| `pod-utilisation` (`pod_overview`) | `/pods/overview` | `pod_cpu_pct_of_request`, `pod_cpu_pct_of_limit`, `pod_memory_pct_of_request`, `pod_memory_pct_of_limit`, `pod_restarts` | none |
|  |  | `pod_running` | **`1` if phase is `Running`, else `0`** |
| `pod_stats` | `/pods/stats` | `pod_cpu_millicores`, `pod_memory_working_set_mib`, `pod_ephemeral_storage_used_mib`, `pod_volume_used_mib` | none |
|  |  | `pod_network_rx_bytes_per_sec`, `pod_network_tx_bytes_per_sec` (with `rate: true`, the default) | **`(bytes_now − bytes_prev) / (t_now − t_prev)`**; needs two polls, so nothing on the first poll; skipped if the counter went down (pod restarted) |
|  |  | `pod_network_rx_bytes_total`, `pod_network_tx_bytes_total` (with `rate: false`) | none: raw counter |
|  |  | `pod_volume_used_pct` | **`100 × used_mib / capacity_mib`** |
| `warnings` (`events`) | `/events` | `k8s_event` (value = event `count`) | **de-duplication**: an event is sent once per change of `last_seen` + `count`; the first poll after a restart only records what exists (sends nothing) |
| `cadvisor` | `/cadvisor?metric=…` | the cAdvisor metric, or `<name>_per_sec` for counters | **sum of the containers per pod** (`sum_by_pod`, default on; the `POD` pause container is skipped); counters (`…_total`) become **`Δvalue / Δt`** as for network |
| `prometheus` | `/prometheus/query` | the name you give | none: the PromQL result as returned |
| `topology` | `/topology` | `cluster_nodes_total`, `cluster_nodes_ready`, `node_ready` (1/0), `topology` (whole document) | none; the document is sent only when its hash changes |
| `control-plane` (`apiserver_health`) | `/apiserver/health` | `apiserver_livez`, `apiserver_readyz` | **`1` if a line of the check says `passed`, else `0`** |
| `energy-native`, `energy-plugs` (`energy`) | `/energy/metrics`, `/energy/plugs` | the native names, e.g. `node_rapl_package_joules_total`, `pi_pmic_rail_amps`, `netdata_<context>_<unit>` | none: values as the hardware reports them |
| `energy-netdata` (`energy`) | `/energy/netdata` | `netdata_agent_up`, `netdata_agent_power_series`, `netdata_agent_used_as_source` | `up` = 1 when the agent answered; `used_as_source` = 1 when the gateway uses it for that node |
| `energy-estimates` (`energy`) | `/energy/estimates` | `energy_estimated_power_watts`, `powerjoular_total_power_watts` | none in the sidecar (the gateway calculates, see 3.2) |
| `http_json` | any path | the name you give | none: the field you pick |

**Optional aggregates.** Any collector can add `aggregate: [sum, avg, min, max, count]`. For each
metric of one poll it then also sends `<metric>_<op>` with `scope="cluster"`, for example
`node_cpu_pct_avg = average of node_cpu_pct over all nodes in that poll`.

**Rates in detail.** The time is the sidecar's monotonic clock at each poll, so with a 60 s
interval a rate is the average over those 60 s. After a sidecar restart the first poll has no
previous value, so the first rate appears one interval later.

---

## 5. Trust evidence (A1 availability, A3 operational stability)

Calculated by the `optimusdb-trust` sink in the sidecar and written to OptimusDB `kbtrust`. Full
field reference: [trust-optimusdb.md](trust-optimusdb.md).

| Attribute | Input sample | Per sample | Value | Score |
|---|---|---|---|---|
| **A1** pod / node / control plane | `pod_running`, `node_ready`, `apiserver_readyz` (1/0) | `checks_total += 1`; `checks_ok += 1` if 1 | `checks_ok / checks_total` over 30 d | = value; passes if ≥ 0.995 |
| **A3** pod | `pod_restarts` (counter) | `+ increase` if the counter grew | restarts in the last 7 d | `max(0, 1 − value / (2 + 1))`; passes if ≤ 2 |
| **A3** node / control plane | `node_ready`, `apiserver_readyz` | `+1` on each 1 → 0 transition | transitions in the last 7 d | same |

```bash
bash /opt/iccs/Scripts/SetupK3sMetric/kbtrust-query.sh --help     # read the records back (host B)
```

---

## 6. What EMS receives

Every sample is one STOMP message on the EMS broker (`localhost:61610` inside the EMS pod), topic
`/topic/<metric>`, for example `/topic/swch_k3s_node_cpu_pct`:

```text
headers:  metric, instance (pod / node), timestamp (ms), source-node, source-endpoint (gateway URL + path),
          cloud, region, zone, swarm-id, label-<name> for every label
body:     {"metricValue": 48.1, "level": 1, "timestamp": 1794609789985}
```

The value in `metricValue` is exactly the value of the tables above: raw, converted or calculated
as listed there.

---

## 7. Reading the values in the swch-metrics-ui (host B)

In the browser, at `http://193.225.251.34/swch-metrics-ui/`:

| Tab | What you see |
|---|---|
| **Dashboard** | *Live metrics*: pick any metric; one line per instance (pod, node, rail …); keeps the last 360 points per line in memory (3 h at a 30 s interval) |
| **Samples** | the latest samples (up to 3000) exactly as sent to EMS (metric, value, labels); filter by cluster, collector or text |
| **Collectors** | every collector, interval, last run, errors; **Run now** |
| **Topology** | nodes per cluster (readiness, zone, cloud, energy source) and the gateway's endpoint catalog with availability |
| **Gateways** | registered clusters and whether each answers |

The same from a shell:

```bash
ui /api/status | jq '{version, gateways: [.gateways[] | {id, ok, cluster}]}'
ui /api/config | jq '.config.collectors[] | {id, type, interval, enabled: (.enabled // true)}'
ui_post /api/collectors/nodes/run | jq '.samples'                     # poll one collector now, see its samples
ui "/api/samples?collector=pod-utilisation&limit=20" | jq '.[] | {metric, value, pod: .labels.pod}'
ui "/api/samples?q=epm-server&limit=50" | jq '.[] | {metric, value}'  # everything about one node
ui /api/metrics | jq -r '.[].metric'                                  # every metric name the UI has seen
ui "/api/series?metric=swch_k3s_node_cpu_pct" | jq '.[] | {instance, last: .points[-1]}'
ui /api/topology | jq '{gateway_id, summary, nodes: [.nodes[] | {name, ready, energy}]}'
```

---

## 8. One metric, end to end: an example

`swch_k3s_pod_cpu_pct_of_limit` for pod `optimusdb1-…` in namespace `optimusddc`:

```bash
# 1. raw: CPU usage (metrics-server) and the CPU limit (pod spec)
$K get --raw /apis/metrics.k8s.io/v1beta1/namespaces/optimusddc/pods | jq '.items[] | {pod: .metadata.name, cpu: [.containers[].usage.cpu]}'
$K -n optimusddc get pods -o json | jq '.items[] | {pod: .metadata.name, limits: [.spec.containers[].resources.limits.cpu]}'
#    e.g. usage "12345678n" (= 12.35 m), limit "500m"
# 2. gateway: converts and calculates 100 × 12.35 / 500 = 2.5
gw "/pods/overview?namespace=optimusddc" | jq '.[] | {pod, cpu_millicores, cpu_limit_m, cpu_pct_of_limit}'
# 3. sidecar: sends it unchanged as swch_k3s_pod_cpu_pct_of_limit (host B)
ui "/api/samples?collector=pod-utilisation&q=optimusdb1" | jq '.[] | select(.metric=="swch_k3s_pod_cpu_pct_of_limit")'
# 4. EMS: topic /topic/swch_k3s_pod_cpu_pct_of_limit, body {"metricValue": 2.5, ...}
```

The values in steps 1 to 3 can differ slightly, because each read is a few seconds apart and
metrics-server refreshes about every 15 s.

---

## 9. Quick reference

| I want … | Raw (host A) | Gateway (host A) | UI / sidecar (host B) |
|---|---|---|---|
| Node CPU / memory now | `$K top nodes` | `gw /nodes/usage` | `ui "/api/samples?collector=nodes"` |
| Pod CPU / memory now | `$K top pods -A` | `gw /pods/usage` | `ui "/api/samples?collector=pods"` |
| Pod % of request / limit | pod spec + `$K top pods` | `gw /pods/overview` | `ui "/api/samples?collector=pod-utilisation"` |
| Pod restarts | `$K get pods -A` (RESTARTS) | `gw /pods/status` | metric `swch_k3s_pod_restarts` |
| Pod network, volumes | `$K get --raw /api/v1/nodes/$N/proxy/stats/summary` | `gw /pods/stats` | collector `pod_stats` (add it in **Collectors**) |
| Warning events | `$K get events -A --field-selector type=Warning` | `gw "/events?type=Warning"` | `ui "/api/samples?collector=warnings"` |
| Throttling, I/O (cAdvisor) | `$K get --raw /api/v1/nodes/$N/proxy/metrics/cadvisor` | `gw "/cadvisor?metric=container_cpu_cfs"` | collector `cadvisor` |
| API server health | `$K get --raw '/readyz?verbose'` | `gw /apiserver/health` | `ui "/api/samples?collector=control-plane"` |
| Nodes, topology | `$K get nodes -o wide` | `gw /topology` | **Topology** tab, `ui /api/topology` |
| Energy (native) | `sudo sh energy-host.sh hw` | `gw "/energy/metrics?format=prometheus"` | `ui "/api/samples?collector=energy-native"` |
| Energy (estimates) | – | `gw /energy/estimates` | `ui "/api/samples?collector=energy-estimates"` |
| Trust A1 / A3 | – | – | `kbtrust-query.sh` (OptimusDB) |
