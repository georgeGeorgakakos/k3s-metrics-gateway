# Release 0.5.1: A1 / A3 inputs stored as-is in OptimusDB

Release 0.5.1 changes what the trust sink on the EMS host writes to OptimusDB `kbtrust`. Until 0.5.0 it wrote
computed values: A1 as a ratio over 30 days, A3 as a count over 7 days. From 0.5.1 it writes, **by default**, the
inputs of A1 and A3 exactly as Kubernetes reports them, one record per subject at every collection, with the
collection timestamp. Nothing is converted, summed or counted.

What is in 0.5.0 is unchanged: [release-0.5.0.md](release-0.5.0.md).

## What is stored at each collection

| Subject | Every | Stored as-is (`raw`) | Kubernetes source |
|---|---|---|---|
| pod | 60 s | `phase` (`Pending` / `Running` / `Succeeded` / `Failed` / `Unknown`); per container `restartCount`, `ready`, `state`, `lastTerminationReason` | `status.phase`, `status.containerStatuses[]` |
| node | 60 s | `Ready` (`True` / `False` / `Unknown`) and every node condition | `status.conditions[]` |
| control plane | 30 s | `/readyz` `http_status`, `result`, `checks` | `GET /readyz?verbose` |

Each record is a `trust_raw` document with `timestamp_ms` / `time`, the subject, the cluster, the collector and the
gateway endpoint. Field reference:
[trust-optimusdb.md, The A1 / A3 inputs as-is](trust-optimusdb.md#the-a1--a3-inputs-as-is-trust_raw-051).

## Changes in behaviour

| | 0.5.0 | 0.5.1 default | To get the 0.5.0 behaviour |
|---|---|---|---|
| A1 / A3 inputs, per collection | not stored | `trust_raw`, as-is | — |
| Computed A1 / A3 (`trust_evidence`, history, `monitoring_snapshot`) | written every 60 s | **not written** | `TRUST_AGGREGATES=on bash upgrade-hostB.sh` (sink option `aggregates: true`) |
| Other samples unchanged | not stored | not stored | `TRUST_CHECKS=on` or `all` (`trust_check`) |

Anything that reads `trust_evidence` or `monitoring_snapshot` from `kbtrust` (the TMS, optimusTrust) gets no new
values unless `aggregates` is switched on; the documents already stored stay as they were.

## Deploy

Only the EMS host needs the new version; the gateway already has the endpoints.

1. **Your PC:** commit, push, wait for CI, then tag `v0.5.1` and push the tag.
2. **Host B:**

   ```bash
   cd /opt/iccs/Scripts/SetupK3sMetric
   B=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.5.1
   for f in deploy/hosts/hostB/upgrade-hostB.sh deploy/hosts/hostB/hostB-ems-sidecar-patch.yaml \
            deploy/hosts/hostB/check-trust.sh deploy/onboard/kbtrust-query.sh; do
     sudo curl -fsSL $B/$f -o $(basename $f); done
   ENERGY_ESTIMATES=on bash upgrade-hostB.sh
   ```

   The script adds the collectors `trust-raw-pods`, `trust-raw-nodes` and `trust-raw-control-plane`, and sets the
   sink to `raw: true`, `aggregates: false`. Options: `TRUST_AGGREGATES=on`, `TRUST_CHECKS=on|all`, `TRUST_RAW=off`.
3. **Host A (optional):** `bash upgrade-hostA.sh` moves the gateway to 0.5.1; 0.5.0 keeps working.

## Check

```bash
# host B: the sink, and the newest records as the sidecar built them
bash check-trust.sh
bash check-trust.sh "" pod
# anywhere: what OptimusDB holds (last 15 minutes by default)
bash kbtrust-query.sh
bash kbtrust-query.sh subject_name=optimusdb1-6fcb6dc7dc-trjzk
SINCE_MIN=1440 bash kbtrust-query.sh subject_kind=control-plane
```

`kbtrust-query.sh` prints one row per subject and collection, for example:

```
TIME                  CLUSTER         KIND          SUBJECT                                   RAW (as collected)
2026-12-06T17:01:11Z  epm-server      pod           optimusddc/optimusdb1-6fcb6dc7dc-trjzk    phase=Running restartCount=optimusdb:0
2026-12-06T17:01:11Z  epm-server      node          epm-server                                Ready=True
2026-12-06T17:01:41Z  epm-server      control-plane kube-apiserver                            /readyz http_status=200 result='readyz check passed'
```

## Not yet verified

- `check_retention` relies on `cruddelete` with `$in` and `$lt` criteria; it is off by default until it is checked
  against the live OptimusDB.
- Write load on OptimusDB: about 37,000 documents a day for epm-server (23 pods).
