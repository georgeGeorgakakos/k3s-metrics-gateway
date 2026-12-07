# Trust evidence in OptimusDB (`optimusdb_trust` sink)

> **Since 0.5.1 the default is raw.** At every collection the sink stores the A1 / A3 inputs exactly as
> Kubernetes reports them, one `trust_raw` document per subject with the collection timestamp: the pod phase and,
> per container, `restartCount`, `ready`, `state` and the last termination reason; the node conditions (`Ready` =
> `True` / `False` / `Unknown`); the HTTP status and result of `/readyz`. Nothing is converted, summed or counted.
> The computed values described below (`trust_evidence`, its hourly history, `monitoring_snapshot`) are written
> only with `aggregates: true`. See [The A1 / A3 inputs as-is](#the-a1--a3-inputs-as-is-trust_raw-051).

The EMS sidecar (`swch-metrics-client`) already receives the k3s metrics of a
cluster from the gateway and publishes them to EMS. Starting with **v0.2.0** the
same sidecar can also turn those metrics into **trust-attribute evidence** and
persist it in **OptimusDB** (`dstype = kbtrust`), where the Trust Management
System (optimusTrust) can read it.

Only the attributes that k3s supports out of the box are produced. These are
the two marked *Yes* or *Partial* for runtime evidence in the Swarmchestrate
Trust Attributes Catalogue:

| ID | Attribute | Subject | Input metric (already collected) | Value | Catalogue SLO (default) |
|----|-----------|---------|----------------------------------|-------|--------------------------|
| **A1** | Availability | pod | `swch_k3s_pod_running` (Running phase per poll) | available checks / observed checks | ≥ 99.5 % over 30 d |
| | | node | `swch_k3s_node_ready` | 〃 | 〃 |
| | | control plane | `swch_k3s_apiserver_readyz` | 〃 | 〃 |
| **A3** | Operational stability | pod | `swch_k3s_pod_restarts` (container restart counter) | unplanned restarts in window | ≤ 2 in 7 d |
| | | node / control plane | ready → not-ready transitions | 〃 | 〃 |
| | evidence only | pod / node | `swch_k3s_k8s_event` Warnings: BackOff, OOMKilling, Unhealthy, Failed, Evicted, Rebooted, NodeNotReady | count | — |

The catalogue says not to count planned replacements as unplanned. A rollout
or reschedule creates a **new pod name**, so it starts a new subject and does
not count as a restart. Only restarts of containers inside the same pod count
towards A3. A1 for pods uses the *Running* phase as a proxy for readiness,
which matches the catalogue's "Partial".

## Data flow

```
Host A (193.225.250.240)                                     Host B (193.225.251.34)
k3s API :6443 ─▶ swch-metrics-gateway :8000 ─▶ Traefik :80 /swch-metrics ══ HTTP :80 ══▶ EMS pod
                                                                                         ├─ swch-metrics-client (sidecar)
                                                                                         │    ├─ ems sink ──STOMP localhost:61610──▶ ems-server
                                                                                         │    └─ optimusdb-trust sink (A1, A3)
OptimusDB agents optimusdb1..3  ◀── Traefik :80 /optimusdb1/swarmkb/command ◀══ HTTP :80 ═══┘   state: /data/trust-state.json (PVC)
   kbtrust datastore (CRDT-replicated)  ──▶ optimusTrust / TMS (store_demo.py retrieve)
```

Host B only makes **outbound** HTTP calls to host A on port 80. No new port is
opened on either host.

## What is written

Every `flush_interval` (60 s by default), one `crudput` per batch of 50 documents:

```http
POST http://193.225.250.240/optimusdb1/swarmkb/command
{"method": {"cmd": "crudput", "argcnt": 1}, "dstype": "kbtrust", "criteria": [ ...documents... ]}
```

| `type` | `_id` | Purpose |
|--------|-------|---------|
| `trust_evidence` | `trust:<cluster>:<kind>:<name>:<A1\|A3>` (pods: `<ns>/<pod>`) | computed value, upserted every flush (`aggregates: true`) |
| `trust_evidence_history` | same + `:<YYYYMMDDTHH>` | hourly append-only copy (`history: true`) |
| `monitoring_snapshot` | `monitoring:<cluster>:<kind>:<name>` | per-subject snapshot in the optimusTrust shape (`device_did`, `monitoring.uptime`) |
| `trust_raw` | `raw:<cluster>:<kind>:<name>:<timestamp_ms>` | **default since 0.5.1**: the A1 / A3 inputs as-is, one per subject and collection (`raw: true`) |
| `trust_check` | `check:<cluster>:<kind>:<name>:<metric>:<timestamp_ms>:<series>` | optional (`checks: true`): other collected samples unchanged, one per sample |

Example (`trust_evidence`, A3):

```json
{
  "_id": "trust:swarm-01:pod:optimusddc/optimusdb1-6d9f7c8b5-k2x7p:A3",
  "type": "trust_evidence", "attribute_id": "A3", "attribute": "Operational stability",
  "role_in_tms": "Calculable", "unit": "count/window",
  "subject": {"kind": "pod", "name": "optimusdb1-6d9f7c8b5-k2x7p", "namespace": "optimusddc", "node": "epm-server",
              "cluster": "swarm-01", "did": "did:swarm:swarm-01:pod:optimusddc:optimusdb1-6d9f7c8b5-k2x7p",
              "workload": "optimusdb1"},
  "subject_kind": "pod", "subject_name": "optimusdb1-6d9f7c8b5-k2x7p", "subject_did": "did:swarm:...",
  "cluster": "swarm-01", "namespace": "optimusddc", "node": "epm-server", "workload": "optimusdb1",
  "value": 1, "score": 0.6667,
  "slo": {"threshold": 2, "operator": "<=", "window": "7d",
          "catalogue_rule": "No more than 2 unplanned restarts in 7 days"},
  "slo_met": true,
  "evidence": {"unplanned_events": 1, "warning_events": 0, "recent_warning_reasons": [],
               "restart_counter": 1.0, "source_metric": "swch_k3s_pod_restarts",
               "method": "increase of container restart counter"},
  "window": {"start": "2026-11-20T09:00:00Z", "end": "2026-11-20T11:00:00Z", "seconds": 604800},
  "updated_at": "2026-11-20T11:00:00Z",
  "producer": {"client": "swch-metrics-client", "sink": "optimusdb-trust", "node_id": "…", "version": "0.2.0"}
}
```

Top-level copies of the subject fields (`subject_kind`, `subject_name`,
`subject_did`, `cluster`, `namespace`, `node`, `workload`) make the common filters short. Nested fields can
be filtered too, with dotted paths and operators (`"evidence.coverage":{"$lt":1}`): see
[query-kbtrust.md](query-kbtrust.md#1-the-api).

**Scores.** A1 `score` = availability ratio.
A3 `score` = `max(0, 1 − events / (max_unplanned_restarts + 1))`: 1.0 with no
events, 0 when the SLO is exceeded. This normalisation is illustrative. The TMS
can recompute its own score from `value` and `evidence`.

**Coverage.** `evidence.coverage` is the share of hours in the window that had
any check. The catalogue says missing checks must not be read as availability,
so a low coverage means the A1 value rests on little evidence.

## Field reference: every column and how it is produced

### Where the inputs come from

The sink computes nothing by calling k3s itself. It reads the samples the sidecar already collects for EMS:

| Input sample | Collector (default interval) | Gateway endpoint | k3s source | Feeds |
|---|---|---|---|---|
| `swch_k3s_pod_running` (1 = Running, else 0) | `pod-utilisation` · `pod_overview` (60 s) | `/pods/overview` | pod `status.phase` from the core API | A1 pod |
| `swch_k3s_pod_restarts` (lifetime counter) | `pod-utilisation` · `pod_overview` (60 s) | `/pods/overview` | sum of `restartCount` of the pod's containers | A3 pod |
| `swch_k3s_node_ready` (1 / 0) | `topology` · `topology` (2 min) | `/topology` | node condition `Ready` | A1 + A3 node |
| `swch_k3s_apiserver_readyz` (1 / 0) | `control-plane` · `apiserver_health` (30 s) | `/apiserver/health` | kube-apiserver `/readyz` | A1 + A3 control plane |
| `swch_k3s_k8s_event` (Warning) | `warnings` · `events` (60 s) | `/events` | Kubernetes events with reason in `warning_reasons` | A3 evidence only |
| topology document | `topology` (2 min) | `/topology` | `kube-system` namespace UID | `cluster_uid` |

Every sample carries `cluster`, `cluster_uid`, `swarm_id` (set by the sidecar for the gateway it came from), so each
cluster gets its own subjects. Only pods of the namespaces in `namespaces` (default `optimusddc`) are tracked.

### How the values are computed

Each sample is added to an **hourly bucket** of its subject. Buckets are kept in `/data/trust-state.json` on the
sidecar PVC, so the windows survive a sidecar restart. Every `flush_interval` (60 s), each subject is evaluated over
its window and the documents are upserted into `kbtrust`.

| Attribute | Per sample | Value at flush | Score | SLO met |
|---|---|---|---|---|
| **A1** | `checks_total += 1`; `checks_ok += 1` if the sample is 1 | `checks_ok / checks_total` over the last `availability_window` (30 d) | = value | `value >= availability_slo` (0.995) |
| **A3 pod** | if the restart counter grew since the last sample: `+ increase` | sum over the last `stability_window` (7 d) | `max(0, 1 − value / (max_unplanned_restarts + 1))` | `value <= max_unplanned_restarts` (2) |
| **A3 node / control plane** | if the previous sample was 1 and this one is 0 (ready → not ready): `+1` | sum over the last 7 d | same | same |

Rules:

- **Rollouts are not restarts.** A redeployed pod gets a new name, so it is a new subject. Only container restarts
  inside the same pod count.
- **The first counter value is a baseline.** Restarts that happened before the sidecar first saw a pod do not count
  (they stay visible in `evidence.restart_counter`).
- **A3 for a pod** is written only after its restart counter has been seen once (or a warning event arrived).
- **Forgotten subjects.** A subject not seen for a whole window (e.g. a deleted pod) is dropped from the sidecar
  state. Its documents stay in OptimusDB with their last `updated_at`.
- **Score** is an illustrative normalisation to 0–1. The TMS can recompute its own score from `value` and `evidence`.

### Columns of `trust_evidence`

| Column | Example | Meaning · how it is produced |
|---|---|---|
| `_id` | `trust:epm-server:pod:optimusddc/optimusdb1-6d9f7c8b5-k2x7p:A3` | `trust:<cluster>:<kind>:<name>:<A1\|A3>`; pods use `<namespace>/<pod>` as name. Node: `trust:epm-server:node:epm-server:A1`. Control plane: `trust:epm-server:control-plane:kube-apiserver:A1`. Same subject → same `_id`, so each flush overwrites the previous version |
| `type` | `trust_evidence` | document kind (latest value) |
| `attribute_id` | `A1` / `A3` | catalogue attribute |
| `attribute` | `Availability` / `Operational stability` | catalogue name |
| `role_in_tms` | `Conditional or calculable` / `Calculable` | role of the attribute in the Trust Management System, from the catalogue |
| `unit` | `ratio` / `count/window` | unit of `value` |
| `value` | `0.9991` / `1` | A1: available ÷ observed checks; A3: unplanned events in the window (see above) |
| `score` | `0.9991` / `0.6667` | normalised 0–1 (see above) |
| `slo.threshold` · `slo.operator` · `slo.window` | `0.995` · `>=` · `30d` | the target the value is compared with (sink options) |
| `slo.catalogue_rule` | `Availability >= 99.5% in a defined 30-day period` | the rule text from the catalogue |
| `slo_met` | `true` | `value` compared with `slo.threshold` using `slo.operator` |
| `evidence` | object | the raw counts behind `value`, per attribute (next table) |
| `window.start` | `2026-11-20T09:00:00Z` | start of the evaluated window: the later of *first time the subject was seen* and *now − window* |
| `window.end` | `2026-11-21T20:14:00Z` | time of the flush |
| `window.seconds` | `2592000` / `604800` | configured window length (30 d / 7 d) |
| `updated_at` | `2026-11-21T20:14:00Z` | time of the flush that wrote the document: older than a few minutes means the sink stopped writing |
| `subject` | object | `kind`, `name`, `namespace`, `node`, `cluster`, `did`, `workload` of the evaluated object |
| `subject_kind` | `pod` / `node` / `control-plane` | copy of `subject.kind` (filterable) |
| `subject_name` | `optimusdb1-6d9f7c8b5-k2x7p` / `epm-server` / `kube-apiserver` | pod name, node name, or `kube-apiserver` |
| `subject_did` | `did:swarm:epm-server:pod:optimusddc:optimusdb1-…` | `did_map` entry if configured, else `did_template` (`did:swarm:{cluster}:{kind}:{id}`) |
| `cluster` | `epm-server` | cluster name of the gateway the samples came from (registered name, or `CLUSTER_NAME`) |
| `cluster_uid` | `4b0e…` | UID of the cluster's `kube-system` namespace (stable across IP or name changes) |
| `swarm_id` | `swarm-01` | swarm the cluster belongs to (`SWARM_ID` on the gateway) |
| `namespace` | `optimusddc` / empty | pod namespace; empty for nodes and the control plane |
| `node` | `epm-server` | node the pod runs on (pods only) |
| `workload` | `optimusdb1` | pods: pod name without the ReplicaSet / StatefulSet / DaemonSet suffix, so all pods of a Deployment share it; nodes: the node name |
| `producer` | `{client, sink, node_id, version}` | which sidecar wrote it: client name, sink id, sidecar instance UUID, software version |

### `evidence` of A1

| Field | Meaning |
|---|---|
| `checks_ok` | samples in the window with value 1 (Running / Ready / readyz ok) |
| `checks_total` | all samples in the window |
| `hours_with_data` | hours in the window that had at least one sample |
| `coverage` | `hours_with_data` ÷ hours from the first sample in the window to now (1.0 = no gaps). A low coverage means the value rests on little evidence: missing checks are **not** counted as available |
| `source_metric` | the input metric (`swch_k3s_pod_running`, `swch_k3s_node_ready`, `swch_k3s_apiserver_readyz`) |
| `method` | `available checks / observed checks` |

### `evidence` of A3

| Field | Meaning |
|---|---|
| `unplanned_events` | the A3 `value`: restarts (pods) or ready → not-ready transitions (nodes, control plane) in the window |
| `warning_events` | Warning events in the window with a reason from `warning_reasons` (BackOff, OOMKilling, Unhealthy, Failed, Evicted, Rebooted, NodeNotReady). Evidence only: they do not change `value` |
| `recent_warning_reasons` | the last 5 such reasons |
| `restart_counter` | pods: the current lifetime restart counter from Kubernetes |
| `source_metric` | `swch_k3s_pod_restarts`, `swch_k3s_node_ready` or `swch_k3s_apiserver_readyz` |
| `method` | `increase of container restart counter` or `ready -> not-ready transitions` |

### Columns of `trust_evidence_history`

Same columns as `trust_evidence`, written once per hour (`history: true`), never overwritten:

| Column | Meaning |
|---|---|
| `_id` | the `trust_evidence` id + `:<YYYYMMDD>T<HH>` (UTC hour), e.g. `…:A1:20261121T20` |
| `type` | `trust_evidence_history` |
| `latest_id` | `_id` of the matching `trust_evidence` document |

### Columns of `monitoring_snapshot`

One per subject, in the shape optimusTrust already reads, overwritten every flush:

| Column | Meaning |
|---|---|
| `_id` | `monitoring:<cluster>:<kind>:<name>` (pods: `<namespace>/<pod>`) |
| `type` | `monitoring_snapshot` |
| `device_did` · `device_name` · `device_type` | = `subject_did`, `subject_name`, `subject_kind` |
| `monitoring.uptime` | the A1 value (`null` if not computed yet) |
| `monitoring.unplanned_restarts` | the A3 value (`null` if not computed yet) |
| `attributes.A1` · `attributes.A3` | the A1 and A3 scores |
| `last_seen` | time of the last sample for this subject |
| `updated_at` · `producer` | as in `trust_evidence` |
| `subject_kind`, `cluster`, `cluster_uid`, `swarm_id`, `namespace`, `node`, `workload` | same as in `trust_evidence` (filterable) |

### The A1 / A3 inputs as-is (`trust_raw`, 0.5.1)

Three collectors of type `trust_raw` read the Kubernetes status objects through the gateway, and the sink stores
each record unchanged with the time of the collection. From gateway **0.5.2** the pod and node records are the
Kubernetes objects themselves (`/pods/status/raw`, `/nodes/status/raw`), including the native timestamps that say
**since when** each state holds; a 0.5.0 / 0.5.1 gateway lacks these endpoints and the collector falls back to
`/pods/status` and `/nodes` (state only, no timestamps).

| Collector | Every | Gateway endpoint | Kubernetes source | `raw` stored (gateway 0.5.2) |
|---|---|---|---|---|
| `trust-raw-pods` | 60 s | `/pods/status/raw` | `pod.status` | `node`, `phase`, `startTime`, `conditions[]` (each `type`, `status`, `lastTransitionTime`), `containerStatuses[]` (`name`, `ready`, `started`, `restartCount`, `state` with `running.startedAt` / `waiting.reason` / `terminated.*`, `lastState.terminated` with `exitCode`, `reason`, `startedAt`, `finishedAt`), and `initContainerStatuses`, `reason`, `message` when present |
| `trust-raw-nodes` | 60 s | `/nodes/status/raw` | `node.status.conditions` | `conditions[]`: each `type` (`Ready`, `MemoryPressure`, …), `status` (`True` / `False` / `Unknown`), `lastTransitionTime`, `lastHeartbeatTime`, `reason`, `message` |
| `trust-raw-control-plane` | 30 s | `/apiserver/health` | `GET /readyz?verbose` | `endpoint`, `http_status` (200, or the error status), `result` (last line, e.g. `readyz check passed`), `checks` (every line) |

Kubernetes keeps only the current state of each condition and container and the time it last changed; it keeps no
history. The `trust_raw` series is that history: one snapshot per subject and collection, each carrying the native
"since" timestamps (`lastTransitionTime`, `startedAt`), so a change between two collections still shows as a new
timestamp.

One document per subject and collection, never overwritten:

| Column | Example | Meaning |
|---|---|---|
| `_id` | `raw:epm-server:pod:optimusddc/optimusdb1-6fcb6dc7dc-trjzk:1796576471000` | cluster, subject kind, subject, collection time (ms) |
| `type` | `trust_raw` | document kind |
| `attribute_ids` | `["A1", "A3"]` | the attributes these inputs belong to |
| `timestamp_ms` · `time` | `1796576471000` · `2026-12-06T17:01:11Z` | when the collector received the record (UTC) |
| `subject`, `subject_kind`, `subject_name`, `namespace`, `node` | `pod`, `optimusdb1-6fcb6dc7dc-trjzk`, `optimusddc`, `epm-server` | what the record is about; the control plane is `kube-apiserver` |
| `cluster`, `cluster_uid`, `swarm_id` | `epm-server`, `4b0e…`, `swarm-01` | as in `trust_evidence` |
| `collector` · `source` | `trust-raw-pods` · `/pods/status` | which collector, which gateway endpoint |
| `raw` | see below | the record as collected |

```json
{"_id": "raw:epm-server:pod:optimusddc/optimusdb1-6fcb6dc7dc-trjzk:1796633011000", "type": "trust_raw",
 "attribute_ids": ["A1", "A3"], "timestamp_ms": 1796633011000, "time": "2026-12-07T08:43:31Z",
 "subject_kind": "pod", "subject_name": "optimusdb1-6fcb6dc7dc-trjzk", "namespace": "optimusddc", "cluster": "epm-server",
 "raw": {"node": "epm-server", "phase": "Running", "startTime": "2026-12-01T09:12:30Z",
         "conditions": [{"type": "Ready", "status": "True", "lastTransitionTime": "2026-12-06T17:03:41Z"}, "…"],
         "containerStatuses": [{"name": "optimusdb", "ready": true, "started": true, "restartCount": 1,
                                "state": {"running": {"startedAt": "2026-12-06T17:03:40Z"}},
                                "lastState": {"terminated": {"exitCode": 137, "reason": "OOMKilled",
                                              "startedAt": "2026-12-01T09:12:40Z", "finishedAt": "2026-12-06T17:03:05Z"}}}]}}
```

A node record (`raw`): `{"conditions": [{"type": "Ready", "status": "True", "lastHeartbeatTime": "2026-12-07T08:42:10Z",
"lastTransitionTime": "2026-12-01T09:12:40Z", "reason": "KubeletReady", "message": "kubelet is posting ready status"}, …]}`.

The sink's `namespaces` and `exclude_pod_regex` choose which pods are stored; they change nothing in a record.
The same records also reach EMS, on `/topic/swch_k3s_trust_raw_pod`, `…_node` and `…_apiserver`, with the record as
the message body.

**Volume.** One record per pod per minute, plus one per node per minute and two for the control plane: about
37,000 documents a day on epm-server (23 pods), sent in batches of `max_docs_per_request` (50). `check_retention`
(for example `30d`) deletes older `trust_raw` and `trust_check` documents once an hour with `cruddelete`; it is off
by default and has not yet been verified against the live OptimusDB.

**When OptimusDB is unreachable** the records stay in the sidecar's memory and are sent at the next successful
flush, oldest first, up to `check_buffer_max` (50,000); beyond that the oldest are dropped and counted in
`checks_dropped`. They are not kept across a restart of the sidecar.

### Other samples unchanged (`trust_check`, optional)

With `checks: true` the sink also stores collected samples unchanged, one document per sample: `metric`,
`metric_name`, `value`, `timestamp_ms`, `time`, subject fields, `collector`, `source`, `labels`, `unit`.
`check_metrics` selects them (empty = `pod_running`, `pod_restarts`, `node_ready`, `apiserver_readyz`, `k8s_event`;
`["*"]` = every sample). These are the numeric samples as the collectors produce them (for example `pod_restarts`
is the sum over the pod's containers); `trust_raw` is the native form.

## Configuration

```yaml
sinks:
  - id: optimusdb-trust
    type: optimusdb_trust
    enabled: true
    options:
      url: ${OPTIMUSDB_URL:-http://193.225.250.240/optimusdb1}
      context: swarmkb
      dstype: kbtrust
      cluster: ${TRUST_CLUSTER:-swarm-01}     # fallback only: since v0.3 each sample carries its cluster
      namespaces: [optimusddc]                # empty = every collected namespace
      flush_interval: 60s
      availability_window: 30d
      availability_slo: 0.995
      stability_window: 7d
      max_unplanned_restarts: 2
      did_map: {"epm-server": "did:swarm:capacity-vm-01"}   # optional: real DIDs
      history: true
      state_path: /data/trust-state.json
      raw: true                               # A1 / A3 inputs as-is, one trust_raw document per subject and collection
      aggregates: false                       # true = also trust_evidence / history / monitoring_snapshot (computed)
      checks: false                           # true = also other samples unchanged as trust_check documents
      check_metrics: []                       # with checks: [] = the A1 / A3 input metrics, ["*"] = every sample
      check_buffer_max: 50000                 # records kept while OptimusDB is unreachable
      check_retention: ""                     # e.g. 30d: delete older trust_raw / trust_check once an hour (off)
collectors:
  - id: pod-utilisation
    type: pod_overview
    metrics: [pod_cpu_pct_of_limit, pod_memory_pct_of_limit, pod_restarts, pod_running]   # pod_running is needed for A1
  - id: control-plane
    type: apiserver_health
    interval: 30s
  - {id: trust-raw-pods, type: trust_raw, interval: 60s, params: {subject: pod}}
  - {id: trust-raw-nodes, type: trust_raw, interval: 60s, params: {subject: node}}
  - {id: trust-raw-control-plane, type: trust_raw, interval: 30s, params: {subject: control-plane}}
```

All options can also be edited in the UI (**Sinks → optimusdb-trust → Edit**).
`dry_run: true` builds the documents without writing them, so you can inspect
them at `GET /api/trust`.

With `render_manifest.py` (new deployments): add
`--optimusdb-url http://<hostA>/optimusdb1 --trust-cluster <name> --trust-namespaces optimusddc`.

## Checking it

Every column is explained in [Field reference](#field-reference-every-column-and-how-it-is-produced) above.
All the read queries (filters, `curl` one-liners, the `kbtrust-query.sh` helper) are in
[query-kbtrust.md](query-kbtrust.md). In short:

```bash
# the A1 / A3 inputs as-is, newest first (host B), and in OptimusDB
curl -s -u admin:$PW "http://193.225.251.34/swch-metrics-ui/api/trust/checks?type=trust_raw&kind=pod&limit=20" | python3 -m json.tool
bash kbtrust-query.sh subject_name=optimusdb1-6fcb6dc7dc-trjzk          # every collection of one pod, last 15 min
SINCE_MIN=1440 bash kbtrust-query.sh subject_kind=node                   # the node, last 24 h
bash kbtrust-query.sh subject_kind=control-plane raw.http_status=500     # failed /readyz collections

# what the sidecar computed (host B, through Traefik)
curl -s -u admin:$PW "http://193.225.251.34/swch-metrics-ui/api/trust" | python3 -m json.tool | head -60
curl -s -u admin:$PW "http://193.225.251.34/swch-metrics-ui/api/trust?violations=true"        # SLO breaches only
curl -s -u admin:$PW "http://193.225.251.34/swch-metrics-ui/api/status" | python3 -c \
  "import sys,json;print([s for s in json.load(sys.stdin)['sinks'] if s['type']=='optimusdb_trust'])"

# what OptimusDB holds (anywhere that can reach host A port 80)
curl -s -X POST http://193.225.250.240/optimusdb1/swarmkb/command -H 'Content-Type: application/json' \
  -d '{"method":{"cmd":"crudget","argcnt":1},"dstype":"kbtrust","criteria":[{"type":"trust_evidence","attribute_id":"A3"}]}' \
  | python3 -m json.tool

# with optimusTrust
python3 store_demo.py retrieve --store kbtrust --where type:trust_evidence --where attribute_id:A1
python3 store_demo.py retrieve --store kbtrust --where type:trust_evidence --where slo_met:false
python3 store_demo.py retrieve --store kbtrust --where type:monitoring_snapshot --where workload:optimusdb1
```

> `store_demo.py --where` splits on `:`, so use `--raw '{"_id": "trust:..."}'`
> to select by `_id`.

## Several clusters (v0.3)

With several gateways ([docs/multi-cluster.md](multi-cluster.md)) every subject is kept per cluster:
`trust:<cluster>:<kind>:<name>:<A1|A3>`, with `cluster`, `cluster_uid` and `swarm_id` in each document. Two
clusters with a node of the same name produce separate documents. Query one cluster with
`{"type":"trust_evidence","cluster":"edge-07"}`.

## Limitations

- A1 for pods is based on the Running phase, not on container readiness or application health.
- A3 counts restarts only from the moment the sidecar first sees a pod. `evidence.restart_counter` carries the
  lifetime counter.
- The other catalogue attributes (A2, A4, B*, C*, …) are not produced: k3s does not expose the evidence for them
  without extra tooling (see the Excel columns *Out of the box* / *Command on host A*).

## Architecture (ArchiMate 3.1)

[`docs/archimate/Swarmchestrate_k3s-Trust-E2E.xml`](archimate/Swarmchestrate_k3s-Trust-E2E.xml) is an Open Group
Exchange Format model (60 elements, 109 relationships, 2 views). Import it in Archi with
*File → Import → Open Exchange XML Model*.

![End-to-end](archimate/view1_end-to-end.png)

![A1 / A3 derivation](archimate/view2_A1-A3-derivation.png)

**Trust evidence lifecycle** (where every field is calculated and stored: per poll → sidecar state in memory and
`/data/trust-state.json` → every 60 s → hourly copy → kbtrust; colour = when the value changes). Model:
[`archimate/Swarmchestrate_Trust-Lifecycle.xml`](archimate/Swarmchestrate_Trust-Lifecycle.xml).

![Trust evidence lifecycle](archimate/view3_trust-lifecycle.png)
