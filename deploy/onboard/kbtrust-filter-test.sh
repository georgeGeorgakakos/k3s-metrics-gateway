#!/usr/bin/env bash
# Shows which kbtrust filters OptimusDB crudget accepts: top-level fields, nested paths ("evidence.coverage"),
# operators ($lt, $gte, $in, $regex, $exists, $ne) and $or. Each line prints the number of documents found.
# Pairs marked "=" must give the same count (top-level copy vs nested path). Runs on any host reaching OptimusDB.
#   bash kbtrust-filter-test.sh            ODB=http://<host>/optimusdb1 bash kbtrust-filter-test.sh
set -uo pipefail
ODB="${ODB:-http://193.225.250.240/optimusdb1}" python3 - <<'PY'
import json, os, urllib.request
ODB = os.environ["ODB"].rstrip("/")
def n(c):
    body = json.dumps({"method": {"cmd": "crudget", "argcnt": 1}, "dstype": "kbtrust", "criteria": [c]}).encode()
    try:
        r = json.load(urllib.request.urlopen(urllib.request.Request(f"{ODB}/swarmkb/command", data=body,
                     headers={"Content-Type": "application/json"}), timeout=60))
    except Exception as e:  # noqa: BLE001
        return f"error {e}"
    d = r.get("data") if isinstance(r, dict) else r
    return len(d if isinstance(d, list) else [] if d is None else [d])
T = {"type": "trust_evidence"}
tests = [
    ("baseline: all trust_evidence",                    T),
    ("top-level  subject_kind = pod",                   {**T, "subject_kind": "pod"}),
    ("nested     subject.kind = pod        (= above)",  {**T, "subject.kind": "pod"}),
    ("top-level  cluster = epm-server",                 {**T, "cluster": "epm-server"}),
    ("nested     subject.cluster = epm-server (= above)", {**T, "subject.cluster": "epm-server"}),
    ("nested     slo.window = 30d          (A1 docs)",  {**T, "slo.window": "30d"}),
    ("top-level  attribute_id = A1         (= above)",  {**T, "attribute_id": "A1"}),
    ("operator   value < 0.999   (A1)",                 {**T, "attribute_id": "A1", "value": {"$lt": 0.999}}),
    ("operator   score >= 0.9",                         {**T, "score": {"$gte": 0.9}}),
    ("nested+op  evidence.coverage < 1     (gaps)",     {**T, "attribute_id": "A1", "evidence.coverage": {"$lt": 1}}),
    ("nested+op  evidence.checks_total >= 100",         {**T, "attribute_id": "A1", "evidence.checks_total": {"$gte": 100}}),
    ("nested+op  evidence.unplanned_events > 0",        {**T, "attribute_id": "A3", "evidence.unplanned_events": {"$gt": 0}}),
    ("$in        subject_kind in [node, control-plane]", {**T, "subject_kind": {"$in": ["node", "control-plane"]}}),
    ("$regex     updated_at today (UTC)",               {**T, "updated_at": {"$regex": "^" + __import__("time").strftime("%Y-%m-%d", __import__("time").gmtime())}}),
    ("$exists    evidence.restart_counter (pod A3)",    {**T, "evidence.restart_counter": {"$exists": True}}),
    ("$ne        slo_met != true  (= violations)",      {**T, "slo_met": {"$ne": True}}),
    ("$or        node OR control-plane     (= $in)",    {**T, "$or": [{"subject_kind": "node"}, {"subject_kind": "control-plane"}]}),
    ("control:   subject.kind = nothing    (expect 0)", {**T, "subject.kind": "nothing"}),
]
print(f"OptimusDB {ODB}  dstype kbtrust\n")
for name, c in tests:
    print(f"  {str(n(c)):>6}  {name:<52} {json.dumps(c)}")
PY
