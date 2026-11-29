"""Build and verify a shadow Memory vector generation, then switch by config.

PostgreSQL stays authoritative.  The shadow collection is written with the
same point IDs and payloads as the live index, so switching
``AGENTONE_MEMORY_COLLECTION`` and restarting API/Worker/Reconciler is atomic
at process start; the old collection is kept for rollback.

Run inside a preview API pod (real Embedding/Qdrant). This script never changes
live config or deletes a collection; ``--delete`` requires an explicit
``--confirm`` and refuses the collection currently in use.
"""
import argparse
import json
import sys

from agentone import ai, config, memory_index
from provider.task_ledger import Ledger

ledger = Ledger(config.DB_DSN)

ITEM_SQL = """SELECT id,owner_id,application_id,end_user_id,agent_id,session_id,
                     scope,key,value,revision,state,content_sha256,memory_instance_id
                FROM memory_items WHERE state='ACTIVE' ORDER BY id"""
FACT_SQL = """SELECT id,owner_id,application_id,end_user_id,agent_id,session_id,
                     scope,text,state,content_sha256,revision,memory_instance_id
                FROM memory_facts
               WHERE state='ACTIVE' AND (expires_at IS NULL OR expires_at>now())
               ORDER BY id"""


def _chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def load_rows():
    out = []
    with ledger._tx() as con:
        for target, sql, keys in (("item", ITEM_SQL, memory_index.ITEM_KEYS),
                                  ("fact", FACT_SQL, memory_index.FACT_KEYS)):
            for row in con.run(sql):
                record = dict(zip(keys, row))
                record["sha256"] = record.pop("sha256")
                out.append((target, record))
    return out


def build(collection, batch):
    assert collection and collection != config.MEMORY_COLLECTION, \
        "shadow collection must differ from the live collection"
    registered = memory_index.register_generation(ledger, collection)
    ai.ensure_collection(collection)
    rows = load_rows()
    written = 0
    for chunk in _chunks(rows, batch):
        texts = [memory_index.text_of(row, target) for target, row in chunk]
        vectors = ai.embed(texts)
        assert len(vectors) == len(texts)
        points = [{"id": memory_index.point_id(target, row["id"], row["revision"]),
                   "vector": vector,
                   "payload": memory_index.payload_of(row, target)}
                  for (target, row), vector in zip(chunk, vectors)]
        ai.upsert(points, name=collection)
        written += len(points)
    return {"collection": collection, "state": registered["state"],
            "rows": len(rows), "written": written}


def verify(collection):
    rows = load_rows()
    expected = {(target, row["id"], row["revision"]): row
                for target, row in rows}
    found = {}
    ids = [memory_index.point_id(target, row["id"], row["revision"])
           for target, row in rows]
    for chunk in _chunks(ids, 100):
        for point in ai.retrieve_points(chunk, name=collection).get("result") or []:
            payload = point.get("payload") or {}
            key = (payload.get("kind"), payload.get("record_id"),
                   payload.get("revision"))
            found[key] = payload
    missing, mismatched = [], []
    for key, row in expected.items():
        payload = found.get(key)
        if payload is None:
            missing.append(key)
        elif (payload.get("sha256") != row["sha256"]
                or payload.get("owner_id") != row["owner_id"]
                or payload.get("state") != "ACTIVE"):
            mismatched.append(key)
    extra = [key for key in found if key not in expected]
    return {"collection": collection, "expected": len(expected),
            "found": len(found), "missing": len(missing),
            "mismatched": len(mismatched), "extra": len(extra),
            "complete": not missing and not mismatched,
            "missing_sample": [list(k) for k in missing[:5]],
            "mismatched_sample": [list(k) for k in mismatched[:5]]}


def delete_collection(collection, confirm):
    if collection in (config.MEMORY_COLLECTION,
                      memory_index.active_collection(ledger)):
        raise SystemExit("refusing to delete the configured or active collection")
    if confirm != collection:
        raise SystemExit("--confirm must repeat the exact collection name")
    import urllib.request
    request = urllib.request.Request(
        "%s/collections/%s" % (config.QDRANT_URL.rstrip("/"), collection),
        method="DELETE")
    with urllib.request.urlopen(request, timeout=30) as response:
        return {"deleted": collection, "status": response.status}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("build", "verify", "activate", "status", "delete"))
    parser.add_argument("--collection", required=False, default="")
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--confirm", default="")
    args = parser.parse_args()
    assert ledger.current_database() == "agentone_preview"
    with ledger._tx() as con:
        database = con.run("SELECT current_database()")[0][0]
    if args.mode == "build":
        result = build(args.collection, max(1, min(args.batch, 64)))
    elif args.mode == "verify":
        result = verify(args.collection)
    elif args.mode == "activate":
        result = memory_index.activate_generation(ledger, args.collection)
    elif args.mode == "status":
        result = {"active": memory_index.active_collection(ledger),
                  "generations": memory_index.generation_rows(ledger)}
    else:
        result = delete_collection(args.collection, args.confirm)
    result["database"] = database
    print(json.dumps(result, sort_keys=True, default=str))
    if args.mode == "verify" and not result["complete"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
