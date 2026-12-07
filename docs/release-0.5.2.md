# Release 0.5.2: native "since when" timestamps in the A1 / A3 records

Release 0.5.1 stores the A1 / A3 inputs as-is, one `trust_raw` record per subject and collection
([release-0.5.1.md](release-0.5.1.md)). Those records held the state at the moment of the collection. Release 0.5.2
adds the timestamps Kubernetes itself keeps for each state, unchanged, so every record also says **since when** the
state holds.

## What is added to each record

| Subject | Native field (copied unchanged) | What it says |
|---|---|---|
| node | `conditions[].lastTransitionTime` | since when the node is `Ready=True` (or `False` / `Unknown`) |
| node | `conditions[].lastHeartbeatTime`, `reason`, `message` | when the kubelet last reported, and why the condition has its status |
| pod | `conditions[].lastTransitionTime`, `startTime` | since when the pod is Ready; when it started |
| container | `state.running.startedAt` | since when the container runs without a restart |
| container | `lastState.terminated`: `startedAt`, `finishedAt`, `exitCode`, `reason` | when the previous run started and ended, and why |
| container | `restartCount`, `ready`, `started`, `state.waiting.reason` | as before, plus e.g. `CrashLoopBackOff` while waiting |

Kubernetes keeps only the current state and the time of its last change, not a history; the series of `trust_raw`
records is the history. Field reference:
[trust-optimusdb.md, The A1 / A3 inputs as-is](trust-optimusdb.md#the-a1--a3-inputs-as-is-trust_raw-051).

## Deploy

The new fields come from the gateway, so **both hosts** are upgraded. Until host A runs 0.5.2, the records keep the
0.5.1 shape (state only); nothing fails.

1. **Your PC:** commit, push, wait for CI, then tag `v0.5.2` and push the tag; wait for the Release workflow.
2. **Host B:**

   ```bash
   cd /opt/iccs/Scripts/SetupK3sMetric
   B=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.5.2
   for f in deploy/hosts/hostB/upgrade-hostB.sh deploy/hosts/hostB/hostB-ems-sidecar-patch.yaml \
            deploy/hosts/hostB/check-trust.sh deploy/onboard/kbtrust-query.sh; do
     sudo curl -fsSL $B/$f -o $(basename $f); done
   ENERGY_ESTIMATES=on bash upgrade-hostB.sh
   ```

3. **Host A:**

   ```bash
   cd /opt/iccs/Scripts/SetupK3sMetric
   A=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.5.2
   sudo curl -fsSL $A/deploy/hosts/hostA/upgrade-hostA.sh -o upgrade-hostA.sh
   bash upgrade-hostA.sh
   ```

## Check

```bash
# host A: the gateway returns the native objects
KEY=$(sudo k3s kubectl -n swarm-system get secret swch-metrics-gateway-auth -o jsonpath='{.data.API_KEY}' | base64 -d)
curl -s -H "X-API-Key: $KEY" http://localhost/swch-metrics/nodes/status/raw | python3 -m json.tool
# host B, after a minute: one row per subject and collection
bash kbtrust-query.sh
```

```
TIME                  CLUSTER     KIND   SUBJECT                                  RAW (as collected)
2026-12-07T08:43:31Z  epm-server  pod    optimusddc/optimusdb1-6fcb6dc7dc-trjzk   phase=Running Ready=True since 2026-12-06T17:03:41Z | optimusdb: restartCount=1 running 2026-12-06T17:03:40Z last=OOMKilled(137) at 2026-12-06T17:03:05Z
2026-12-07T08:43:31Z  epm-server  node   epm-server                               Ready=True since 2026-12-01T09:12:40Z heartbeat 2026-12-07T08:42:10Z
```

(The values above are illustrative.)
