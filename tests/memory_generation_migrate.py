"""Build, verify and switch a shadow Memory vector generation.

PostgreSQL owns the active-generation pointer.  The shadow collection uses the
same point IDs and payloads as the live index, so switching is one transaction
in ``memory_generations`` and needs no restart; the old collection stays for
rollback.  Activation without ``--force`` requires a fresh, complete coverage
record written by ``verify``.

Run inside a preview API pod (real Embedding/Qdrant). The script never edits
deployment config. ``purge`` deletes only a shadow/retired collection after an
explicit ``--confirm`` that repeats its name.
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
                out.append((target, dict(zip(keys, row))))
    return out


def _write(collection, rows, batch):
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
    return written


def build(collection, batch):
    assert collection and collection != config.MEMORY_COLLECTION, \
        "shadow collection must differ from the live collection"
    registered = memory_index.register_generation(ledger, collection)
    ai.ensure_collection(collection)
    rows = load_rows()
    written = _write(collection, rows, batch)
    report = verify(collection)
    return {"collection": collection, "state": registered["state"],
            "rows": len(rows), "written": written, "verify": report}


def _scan(collection):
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
    return rows, expected, missing, mismatched, extra


def verify(collection, record=True):
    rows, expected, missing, mismatched, extra = _scan(collection)
    covered = len(expected) - len(missing) - len(mismatched)
    if record:
        memory_index.record_coverage(ledger, collection, len(expected), covered)
    return {"collection": collection, "expected": len(expected),
            "found": len(expected) - len(missing), "covered": covered,
            "missing": len(missing), "mismatched": len(mismatched),
            "extra": len(extra),
            "complete": not missing and not mismatched,
            "missing_sample": [list(k) for k in missing[:5]],
            "mismatched_sample": [list(k) for k in mismatched[:5]]}


def catch_up(collection, batch):
    rows, expected, missing, mismatched, _ = _scan(collection)
    by_key = {(target, row["id"], row["revision"]): (target, row)
              for target, row in rows}
    targets = [by_key[key] for key in missing + mismatched if key in by_key]
    written = _write(collection, targets, batch) if targets else 0
    report = verify(collection)
    return {"collection": collection, "repaired": written, "verify": report}


def purge(collection, confirm):
    if collection in (config.MEMORY_COLLECTION,
                      memory_index.active_collection(ledger)):
        raise SystemExit("refusing to delete the configured or active collection")
    if confirm != collection:
        raise SystemExit("--confirm must repeat the exact collection name")
    state = {row["collection"]: row["state"]
             for row in memory_index.generation_rows(ledger)}
    if state.get(collection) not in ("SHADOW", "RETIRED"):
        raise SystemExit("only a shadow or retired generation can be purged")
    deleted = ai.delete_collection(collection)
    return {"collection": collection,
            "deleted": memory_index.mark_deleted(ledger, collection),
            "qdrant": deleted}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=(
        "build", "verify", "catch_up", "activate", "status", "purge"))
    parser.add_argument("--collection", required=False, default="")
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--confirm", default="")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    assert ledger.current_database() == "agentone_preview"
    with ledger._tx() as con:
        database = con.run("SELECT current_database()")[0][0]
    batch = max(1, min(args.batch, 64))
    if args.mode == "build":
        result = build(args.collection, batch)
    elif args.mode == "verify":
        result = verify(args.collection)
    elif args.mode == "catch_up":
        result = catch_up(args.collection, batch)
    elif args.mode == "activate":
        result = memory_index.activate_generation(
            ledger, args.collection, force=args.force)
    elif args.mode == "status":
        result = {"active": memory_index.active_collection(ledger),
                  "generations": memory_index.generation_rows(ledger)}
    else:
        result = purge(args.collection, args.confirm)
    result["database"] = database
    print(json.dumps(result, sort_keys=True, default=str))
    if args.mode == "verify" and not result["complete"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
