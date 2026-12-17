# Changelog

## 0.7.0: push mode for k3s hosts behind NAT
Release notes and short deploy: [docs/release-0.7.0.md](docs/release-0.7.0.md); details: [docs/push-mode.md](docs/push-mode.md).

- Gateway `CONNECT_MODE=push`: registers as `relay://<cluster>` and keeps one WebSocket open to the sidecar's
  `/api/relay` (registration token); runs each request it receives against itself (API key enforced) and answers
  on the same connection; reconnects with backoff. Status in `/registration` and `/status` (`push`).
- Sidecar: `relay://` gateways in `/api/register`; WebSocket `/api/relay`; `GatewayClient` sends requests to a
  push-mode gateway over its connection (waits up to `RELAY_CONNECT_WAIT` for a reconnect); `GET /api/relays`;
  gateways show `mode` and `relay`; UI badge "push".
- `onboard-k3s-host.sh`: `MODE=auto|push|pull` (auto: private host address and no `PUBLIC_URL` → push), stored
  as `CONNECT_MODE` in the identity ConfigMap; step 6 waits for the push connection.
- `upgrade-hostB.sh` lists the push endpoint and each gateway's mode.
- Dependency `websockets>=12` made explicit.

## 0.6.0: pipower (PiEnergyMetrics_estimator) on every Raspberry Pi node
Release notes and short deploy: [docs/release-0.6.0.md](docs/release-0.6.0.md); details: [docs/energy-pipower.md](docs/energy-pipower.md).

- New DaemonSet `pipower` (`energy/derived/22-pipower.yaml`) on nodes labelled `energy-board=rpi` or `rpi5`; image
  `ghcr.io/georgegeorgakakos/pipower` (pipower from PiEnergyMetrics_estimator at a pinned commit, linux/arm64 + amd64).
  Every `pipower watch --format json` sample is copied unchanged into `pipower.prom` (`pipower_power_watts`,
  `_cpu_utilization_ratio`, `_arm_frequency_megahertz`, `_core_volts`, `_soc_temperature_celsius`,
  `_throttled_flags`, `_sample_timestamp_seconds`, `pipower_info`, `pipower_up`), each labelled `backend`.
- Gateway: `backend="pmic"` (Pi 5 / 500 / CM5) is served by `/energy/metrics` as `quality="measured"`;
  `backend="model"` (Pi 4 and older) by `/energy/estimates` as `quality="estimated"`, `method="pipower-model"`.
  Units added for `_megahertz`, `_celsius`, `_ratio`, `_seconds`.
- Per-node model constants in ConfigMap `swch-energy-pipower` (`PIPOWER_FILE=` in `deploy-energy.sh`), or the
  host's `/etc/pipower/config.json` from `pipower calibrate`.
- `deploy-energy.sh`: new step 5 (pipower, `PIPOWER=on` by default); PowerJoular is now optional
  (`POWERJOULAR=on`, default off); the result shows pipower per Pi.
- CI builds the pipower image and runs it against pipower's fake `vcgencmd` (Pi 4 and Pi 5); the release builds it.

## 0.5.3: swch-vm-power fix
Release notes and short deploy: [docs/release-0.5.3.md](docs/release-0.5.3.md).

- `swch-vm-power` image: adds `scikit-learn` (1.9.1). The Cloud Energy model is trained through `XGBRegressor`, which
  needs it; on a host whose CPU is identified, the 0.5.0 – 0.5.2 images stopped with `ImportError: sklearn needs to be
  installed` and wrote no `cloud_energy_*` metrics. CI found it once its runner's CPU (AMD EPYC 7763) was identified.
- No change to the gateway, the sidecar or the `trust_raw` records (same as 0.5.2).

## 0.5.2: native "since when" timestamps in the A1 / A3 records
Release notes and short deploy: [docs/release-0.5.2.md](docs/release-0.5.2.md).

- Gateway: `GET /pods/status/raw` and `GET /nodes/status/raw` return the Kubernetes status objects unchanged:
  pod `phase`, `startTime`, `conditions` (with `lastTransitionTime`), `containerStatuses` (`restartCount`,
  `state.running.startedAt`, `lastState.terminated` with `exitCode`, `reason`, `startedAt`, `finishedAt`); node
  `conditions` (`status`, `lastTransitionTime`, `lastHeartbeatTime`, `reason`, `message`).
- Collector `trust_raw` reads them and stores them as-is in `trust_raw.raw`; on a 0.5.0 / 0.5.1 gateway it falls back
  to `/pods/status` and `/nodes` (remembered per gateway).
- `kbtrust-query.sh` and `check-trust.sh` show `Ready=True since …`, `running <startedAt>`, the last termination.

## 0.5.1: A1 / A3 inputs stored as-is in OptimusDB
Release notes and short deploy: [docs/release-0.5.1.md](docs/release-0.5.1.md).

- New collector type `trust_raw` (`subject: pod | node | control-plane`) reading the native fields through the
  existing gateway endpoints: pod phase and, per container, `restartCount`, `ready`, `state`, last termination
  reason (`/pods/status`); node conditions, `Ready` = `True` / `False` / `Unknown` (`/nodes`); `/readyz` HTTP status
  and result (`/apiserver/health`). Default collectors `trust-raw-pods` (60 s), `trust-raw-nodes` (60 s),
  `trust-raw-control-plane` (30 s). No gateway upgrade needed.
- Trust sink (`optimusdb_trust`): stores every such record as-is as a `trust_raw` document, one per subject and
  collection, with the collection timestamp (`raw: true`, default). The computed A1 / A3 documents
  (`trust_evidence`, history, `monitoring_snapshot`) are now **off by default** (`aggregates: false`).
  `checks: true` stores other samples unchanged as `trust_check` (`check_metrics`, `["*"]` = all). Unsent records
  are kept for the next flush up to `check_buffer_max`; optional `check_retention` (`cruddelete`).
- Sidecar API: `GET /api/trust/checks?type=&kind=&metric=&subject=&limit=` (newest first); sink status adds `raw`,
  `aggregates`, `checks_written`, `checks_buffered`, `checks_dropped`.
- `upgrade-hostB.sh`: `TRUST_RAW=on` (default), `TRUST_AGGREGATES=off` (default), `TRUST_CHECKS=off|on|all`,
  `TRUST_COLLECTORS=on` (adds the `trust-raw-*` collectors and switches on the A1 / A3 input collectors).
- `kbtrust-query.sh`: default type `trust_raw`, last `SINCE_MIN` (15) minutes unless a `timestamp_ms` filter is
  given; table views for `trust_raw` and `trust_check`. `check-trust.sh` shows the raw records.
- Regenerated `deploy/k3s/swch-metrics-gateway.yaml` (the `energy-netdata` collector), which failed CI on 0.5.0.

## 0.5.0: Cloud Energy estimates, devices and ARM, Netdata
Release notes and short deploy: [docs/release-0.5.0.md](docs/release-0.5.0.md).

- **swch-vm-power** (`energy/derived/21-vm-power.yaml`, image `ghcr.io/georgegeorgakakos/swch-vm-power`): Green
  Coding's Cloud Energy model (XGBoost trained on SPECpower, MIT, pinned commit) for k3s nodes without a power
  sensor. It identifies the host CPU from `/proc/cpuinfo` in Cloud Energy's CPU data (or ConfigMap
  `swch-vm-power-hosts`), predicts host power and takes the VM's share (vCPUs / host threads). Metrics
  `cloud_energy_*`; writes no value when the host is unknown (`status="needs-host-spec"`).
- Gateway: `/energy/estimates` passes `cloud_energy_*` through with `method="cloud-energy-xgboost"` and uses
  CCF only for VM nodes without it. `?format=prometheus` now carries the `method` label.
- `energy/scripts/deploy-energy.sh`: deploys the native layer, estimates and swch-vm-power on one cluster from the
  release tag, waits for each part and prints the method and value per node. Guide: `docs/deploy-energy-0.5.0.md`;
  host descriptions template `energy/derived/hosts.example.yaml`.
- `upgrade-hostB.sh`: `ENERGY_ESTIMATES=on` enables the energy-estimates collector; `OPTIMUSDB_URL` and
  `TRUST_CLUSTER` overrides now reach the config update (they were passed as literal text).
- **Devices and ARM.** PowerJoular sidecar image (PowerJoular 2.0.0, Joular Core 0.1.1, CPU Load 0.1.0, built
  from source, linux/arm64) is now built by the release workflow as `powerjoular-sidecar:<version>`; `20-powerjoular.yaml`
  points to it and runs privileged so PowerJoular can read `/proc/device-tree/model`. `deploy-energy.sh` deploys it
  on nodes labelled `energy-board=rpi`. CCF fallback uses CCF's Graviton coefficients (0.4743 / 1.6930 W per vCPU)
  for ARM nodes and labels every estimate with `arch` and `coefficients`. swch-vm-power names the ARM core
  (implementer / part) when `/proc/cpuinfo` has no model name. Guide: `docs/energy-devices-and-arm.md`.
- **Netdata** (`gateway/netdata.py`): the gateway detects Netdata agents per node (Helm child pods
  `app=netdata,role=child`, pods annotated `swarmchestrate.eu/netdata=true`, and host agents on
  `<node IP>:19999`, checked with `/api/v1/info`), reads `/api/v1/allmetrics?format=json` and keeps the charts
  whose units are power or energy (W, mW, kW, J, kJ, Wh, kWh) as `netdata_<context>_<unit>`, measured,
  unchanged. `NETDATA=auto` (default) uses Netdata only on nodes without another native source, `always` on every
  node where it has power charts, `off` disables it. New `GET /energy/netdata`; `netdata` in `/capabilities`
  and `/energy/sources`. Optional install `energy/optional/netdata-helmchart.yaml` (`deploy-energy.sh
  NETDATA_INSTALL=yes`); `energy-host.sh` and `energy-cluster.sh` show what Netdata provides.
- Client: energy collector `layer: netdata` (`/energy/netdata`): `netdata_agent_up`, `netdata_agent_power_series`,
  `netdata_agent_used_as_source` per agent; default collector `energy-netdata` (2 min), added by
  `upgrade-hostB.sh`. Collector type renamed *Energy (native, plugs, Netdata, estimates)*. UI demo shows energy
  samples (Netdata on the edge node, Cloud Energy on the VMs, the agent list).
- `upgrade-hostA.sh` sets `ENERGY_DERIVED=true` on the gateway (override `ENERGY_DERIVED=false`) and checks
  `/energy/estimates`; before, the `energy-estimates` collector failed with HTTP 409 on gateways left at `false`.
- `docs/energy-e2e.md`: end-to-end guide (once per cluster, automatic per node for VM / bare metal / Pi /
  Jetson / ARM, path to EMS, one-time manual actions, checks, Netdata detection and use).
- Release workflow builds and pushes the swch-vm-power image (amd64, arm64); CI builds it and checks that it
  starts and writes its metrics.
- `docs/energy-estimates.md`: the exact estimate calculation (inputs, coefficients, worked example, check by
  hand), why cloud VMs have no native power reading, and a comparison of ready-made alternatives.
- `upgrade-hostA.sh` finds the registration token itself: argument, `$REGISTRATION_TOKEN`, the existing Secret
  on host A, or host B over SSH (`HOSTB_SSH=user@host`). Upgrades no longer need the token typed in.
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
