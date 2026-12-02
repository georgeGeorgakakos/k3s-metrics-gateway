# Changelog

## Unreleased
- Fix CI: `tests/test_multicluster.py` and `tests/test_trust.py` imported `tests.test_client`, which only works with
  `python -m pytest`; CI runs `pytest` (failing since 0.3.0). They now import `test_client`.
- `docs/metrics-raw-and-calculated.md`: how to read every metric raw (k3s), through the gateway and in the UI, and
  every calculation with its formula (gateway, sidecar collectors, trust).

## 0.4.0: energy
- **Energy** ([energy/README.md](energy/README.md)): native power and energy of every node, passed through
  unchanged. `energy/manifests` (namespace `swch-energy`): Node Feature Discovery, `energy-probe` (detects RAPL,
  Raspberry Pi 5 PMIC, hwmon/INA3221, BMC, NVIDIA GPU and labels the node), node-exporter (rapl, hwmon, textfile),
  `pi5-pmic`, `ipmi-exporter`, `nvidia-gpu-exporter`, smart-plug list, NetworkPolicy; single-file bundle
  `deploy/k3s/swch-energy.yaml` (`make energy-manifest`). Optional derived layer `energy/derived` (PowerJoular).
- Gateway: `GET /energy/sources`, `/energy/metrics` (json or Prometheus text), `/energy/plugs` (Shelly Gen1/Gen2,
  Tasmota), `/energy/estimates` (Cloud Carbon Footprint model and PowerJoular, only with `ENERGY_DERIVED=true`);
  `energy exporters` in `/capabilities`; per-node `energy` block and `/energy/*` in the topology catalog.
  `render_manifest.py --energy-namespace`, `--energy-derived`.
- Client: collector type `energy` (`layer: native | plugs | estimates`); default collectors `energy-native`,
  `energy-plugs` (on) and `energy-estimates` (off); `upgrade-hostB.sh` adds them to a saved config.
- `energy/scripts/`: `energy-host.sh` (all native readings of one host), `energy-cluster.sh` (through the gateway),
  `energy-ui.sh` (as the EMS sidecar / UI sees them).
- `docs/archimate/Swarmchestrate_Trust-Lifecycle.xml` + view 3: where every kbtrust field is calculated and stored.
- `kbtrust-query.sh`: nested paths (`subject.kind=pod`) and `--criteria '<json>'` with operators;
  `deploy/onboard/kbtrust-filter-test.sh`; `docs/query-kbtrust.md` corrected: OptimusDB `crudget` filters nested
  fields and supports `$lt $lte $gt $gte $ne $in $regex $exists $contains $all $or $and`.
- `deploy/README.md`: one page with the files per host (repo / generated on the host) and one command per host.
- `deploy/onboard/kbtrust-query.sh` and `docs/query-kbtrust.md`: read the trust records from OptimusDB.
- `docs/trust-optimusdb.md`: field reference (every column of the kbtrust documents and how it is computed);
  corrected `_id` examples for nodes and the control plane (no `/` before the name).
- `e2e-check.sh`: smaller `ems_events` query (200 events / 5 min, 90 s timeout); a slow OptimusDB answer is a
  warning, not a failure.
- `make-autoregister-manifest.sh`: falls back to the template on `main`; the generated manifest and
  `fleet-api-key` are in `.gitignore`. Docs download the scripts from `main`.
- Fix: a gateway registering for the first time is matched with an existing hand-configured entry whose URL is
  an `${ENV:-default}` placeholder (before, it was added a second time and polled twice).

## 0.3.1: zero-touch onboarding
- The gateway works out its public URL (`http://<control-plane node ExternalIP/InternalIP><ROOT_PATH>`) and cluster
  name (control-plane node name) when `PUBLIC_URL` / `CLUSTER_NAME` are not set; overrides `PUBLIC_HOST`,
  `PUBLIC_URL`, `CLUSTER_NAME`. In-cluster `GATEWAY_URL`s are never sent to EMS.
- `deploy/onboard/make-autoregister-manifest.sh` (EMS host): one manifest (token, fleet API key, REGISTER_URL,
  gateway) for every new k3s host; `deploy/onboard/cloud-init-k3s-swch.yaml` example.
- `deploy/onboard/e2e-check.sh`: end-to-end check (sidecar UI, EMS broker, OptimusDB kbtrust and ems_events);
  `docs/add-k3s-host.md`: step-by-step guide with diagrams, requirements checklist and file map.
- `deploy/hosts/`: upgrade scripts for the existing EMS host and workload host (no secrets); READMEs for
  `deploy/onboard/` and `deploy/hosts/`.

## 0.3.0: one sidecar, many k3s clusters; self-registration
- **Many gateways per client**: `gateways:` list (one per k3s cluster). Every collector runs against every
  enabled gateway (or the ones in its `gateways:`). Samples carry `cluster`, `cluster_uid`, `swarm_id`, `gateway`.
  One unreachable cluster does not affect the others (collector status `degraded`). Old single `gateway:` configs
  are converted automatically.
- **Self-registration**: gateways with `REGISTER_URL`/`REGISTER_TOKEN` announce themselves to the EMS sidecar
  (`POST /api/register`, Bearer token) and send a heartbeat every 5 min. The sidecar adds or updates the gateway
  (matched by cluster UID or URL), persists it and starts polling. `auto_approve`, `stale_after`. Gateway endpoints
  `GET/POST /registration`.
- **Onboarding**: `deploy/onboard/onboard-k3s-host.sh` (kubectl + curl only) and the release asset
  `swch-metrics-gateway-onboard.yaml`. Renderer: `--register-url`, `--register-token`, `--public-url`,
  `--register-interval`, `--onboard-template`. `--role ems` without `--gateway-url` starts empty and waits for
  registrations.
- **EMS sink**: headers `cluster`, `cluster-uid`, `gateway`; `source-endpoint` per cluster; `body_labels`
  (default `[cluster]`) adds the cluster to the event body; `instance_template`; `{cluster}` in `destination`.
- **Trust sink**: subjects per cluster (`trust:<cluster>:...`), `cluster_uid` and `swarm_id` in every document.
  v0.2 state is migrated.
- **UI**: Gateways tab (status, heartbeat, test, enable/disable, edit, delete, registration info, onboarding
  command); multi-cluster header and KPIs; cluster column and filter in Samples; cluster selector in Topology;
  per-gateway collector breakdown. The demo shows three clusters.
- API: `GET /api/gateways`, `POST /api/gateways/{id}/test|enabled`, `DELETE /api/gateways/{id}`,
  `GET /api/topology?gateway=`, `GET /api/samples?cluster=`.

## 0.2.0 — trust evidence to OptimusDB
- **New sink `optimusdb_trust`**: computes A1 Availability (pod_running / node_ready / apiserver_readyz) and
  A3 Operational stability (container restart increase, ready→not-ready transitions, warning events as evidence)
  over rolling windows. Upserts `trust_evidence`, hourly `trust_evidence_history` and `monitoring_snapshot`
  documents into OptimusDB (`POST /optimusdb1/swarmkb/command`, `crudput`, `dstype=kbtrust`). Window state is kept
  on the client PVC.
- Client API `GET /api/trust` (filters: `attribute`, `kind`, `violations`, `flush`).
- Default config: `pod_running` added to the pod-utilisation whitelist; new `control-plane` collector
  (`apiserver_health`); `optimusdb-trust` sink (disabled until enabled).
- `render_manifest.py`: `--optimusdb-url`, `--trust-cluster`, `--trust-namespaces`.
- Durations accept `d` and `w` (e.g. `7d`). UI supports `number` options.

## 0.1.0 — initial release
- **Gateway** (`swch-gateway`): one REST API over metrics-server, kubelet (summary, cAdvisor, resource, probes),
  the core API (pod status, utilisation, events, nodes), API-server metrics/health, custom/external metrics adapters
  and optional Prometheus.
- **Topology publisher**: ConfigMap `swch-metrics-topology` (identity, nodes, zones/clouds, capacity, endpoint
  catalog with availability), rewritten only when it changes.
- **EMS sidecar attacher**: patches `swch-metrics-client` into `emsserver-ems-server` whenever EMS is (re)deployed.
- **Metrics client** (`swch-metrics-client`): 10 collector types, 4 sinks (EMS STOMP, JSONL, webhook, log),
  per-collector intervals, filters, aggregates, plugin loading, hot reload.
- **Swarmchestrate-branded UI**: dashboard with live charts, collector/sink editors, topology view, samples, YAML editor.
- k3s auto-deploy manifest + render script for cluster-builder; GitHub Pages site with interactive figures and live demo.
