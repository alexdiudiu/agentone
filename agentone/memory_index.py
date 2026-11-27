"""Derived vector index for Memory.

PostgreSQL is authoritative; Qdrant points can always be rebuilt.  Each index
job resolves the row by (owner, id), so a stale job cannot index another
tenant's memory or resurrect a deleted one.
"""
import logging
import uuid

from . import ai
from .lease import LeaseLost, check

log = logging.getLogger("agentone.memory_index")

ITEM_SQL = """SELECT id,owner_id,application_id,end_user_id,agent_id,session_id,
                     scope,key,value,revision,state,content_sha256,memory_instance_id
                FROM memory_items WHERE id=:i AND owner_id=:o"""
ITEM_KEYS = ("id", "owner_id", "application_id", "end_user_id", "agent_id",
             "session_id", "scope", "key", "value", "revision", "state", "sha256", "memory_instance_id")

FACT_SQL = """SELECT id,owner_id,application_id,end_user_id,agent_id,session_id,
                     scope,text,state,content_sha256,revision,memory_instance_id
                FROM memory_facts WHERE id=:i AND owner_id=:o"""
FACT_KEYS = ("id", "owner_id", "application_id", "end_user_id", "agent_id",
             "session_id", "scope", "text", "state", "sha256", "revision", "memory_instance_id")


def _table(target):
    if target == "item":
        return "memory_items"
    if target == "fact":
        return "memory_facts"
    raise ValueError("unknown memory target %r" % (target,))


def load(ledger, target, target_id, owner):
    sql, keys = (ITEM_SQL, ITEM_KEYS) if target == "item" else (FACT_SQL, FACT_KEYS)
    with ledger._tx() as con:
        rows = con.run(sql, i=target_id, o=owner)
        return dict(zip(keys, rows[0])) if rows else None


def mark(ledger, target, target_id, state, revision=None, guard=None):
    sql = "UPDATE %s SET index_state=:s WHERE id=:i" % _table(target)
    params = {"s": state, "i": target_id}
    if revision is not None:
        sql += " AND revision=:r"
        params["r"] = int(revision)
    with ledger._tx() as con:
        check(guard, con)
        rows = con.run(sql + " RETURNING id", **params)
        return bool(rows)


def text_of(row, target):
    if target == "item":
        return "%s: %s" % (row.get("key") or "", row.get("value") or "")
    return row.get("text") or ""


def payload_of(row, target):
    payload = {
        "kind": target,
        "record_id": row.get("id"),
        "owner_id": row.get("owner_id"),
        "application_id": row.get("application_id"),
        "end_user_id": row.get("end_user_id"),
        "agent_id": row.get("agent_id"),
        "memory_instance_id": row.get("memory_instance_id"),
        "session_id": row.get("session_id"),
        "scope": row.get("scope"),
        "state": row.get("state"),
        "revision": row.get("revision", 0),
        "sha256": row.get("sha256"),
    }
    if target == "fact":
        # Mem0 reads these identity keys; text stays in PostgreSQL.  The
        # adapter's search rehydrates `data` from PG before returning a hit.
        payload.update({
            "hash": row.get("sha256"),
            "user_id": row.get("owner_id"),
            "run_id": row.get("session_id"),
        })
    return payload


def point_id(target, record_id, revision):
    """Different revisions never write or delete the same Qdrant point."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL,
                          f"agentone:memory:{target}:{record_id}:{revision}"))


def hit_record_id(hit):
    # Existing collections used the record UUID directly as the point ID.
    return (hit.get("payload") or {}).get("record_id") or hit.get("id")


def hit_matches_revision(hit, revision):
    return (hit.get("payload") or {}).get("revision") == revision


def _delete_points(ids):
    try:
        ai.delete(ids)
    except ai.AiError as exc:
        if exc.status != 404:
            raise


def index_one(ledger, target, target_id, owner, action="upsert", revision=None,
              guard=None):
    check(guard)
    row = load(ledger, target, target_id, owner)
    if row is None:
        return {"indexed": False, "skipped": "missing"}
    current = int(row["revision"])
    if revision is not None and current != int(revision):
        return {"indexed": False, "skipped": "stale"}
    state = row["state"]
    if state == "CANDIDATE" or (state == "ACTIVE" and action == "delete"):
        return {"indexed": False, "skipped": state.lower()}

    # Retire only older generations; a delayed request cannot touch a newer one.
    retired = [target_id]  # legacy point
    if current > 1:
        retired.append(point_id(target, target_id, current - 1))
    try:
        if state != "ACTIVE" or not text_of(row, target).strip():
            check(guard)
            _delete_points(retired + [point_id(target, target_id, current)])
            check(guard)
            marked = mark(ledger, target, target_id, "INDEXED", revision=current, guard=guard)
            return {"indexed": False, "deleted": True, "current": marked}

        check(guard)
        vector = ai.embed([text_of(row, target).strip()])[0]
        check(guard)
        ai.upsert([{"id": point_id(target, target_id, current), "vector": vector,
                    "payload": payload_of(row, target)}])
        check(guard)
        _delete_points(retired)
        check(guard)
        marked = mark(ledger, target, target_id, "INDEXED", revision=current, guard=guard)
        return {"indexed": marked, "dim": len(vector), "current": marked}
    except LeaseLost:
        raise
    except Exception:
        try:
            check(guard)
            mark(ledger, target, target_id, "FAILED", revision=current, guard=guard)
        except LeaseLost:
            raise
        except Exception:
            log.exception("failed to record index failure for %s/%s",
                          target, target_id)
        raise
