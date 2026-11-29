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


def reconcile_pending(ledger, limit=100):
    """Requeue missing or failed derived work without changing terminal jobs."""
    queued = 0
    for target in ("item", "fact"):
        with ledger._tx() as con:
            rows = con.run(
                """SELECT id,owner_id,revision,state FROM %s
                    WHERE index_state IN ('PENDING','FAILED')
                      AND state <> 'CANDIDATE'
                      AND NOT EXISTS (
                          SELECT 1 FROM ledger_jobs j
                           WHERE j.tenant=owner_id AND j.kind='memory_index'
                             AND j.payload->>'target'=:target
                             AND j.payload->>'id'=%s.id
                             AND j.payload->>'revision'=(%s.revision)::text
                             AND j.state IN ('QUEUED','RUNNING','RECOVERING'))
                    ORDER BY updated_at,id LIMIT :limit FOR UPDATE SKIP LOCKED"""
                % (_table(target), _table(target), _table(target)),
                limit=limit, target=target)
            for record_id, owner, revision, state in rows:
                # Any live work for this revision owns the attempt. Terminal
                # ledger rows stay immutable and a repair receives a fresh key.
                existing = con.run(
                    """SELECT id FROM ledger_jobs
                        WHERE tenant=:o AND kind='memory_index'
                          AND payload->>'target'=:t AND payload->>'id'=:i
                          AND payload->>'revision'=:r
                          AND state IN ('QUEUED','RUNNING','RECOVERING')
                        LIMIT 1""",
                    o=owner, t=target, i=record_id, r=str(revision))
                if existing:
                    continue
                ledger.enqueue(
                    "memory_index",
                    {"kind": "memory_index", "target": target, "id": record_id,
                     "owner_id": owner, "revision": int(revision),
                     "action": "upsert" if state == "ACTIVE" else "delete"},
                    tenant=owner, connection=con)
                queued += 1
    return queued



def expire_facts(ledger, limit=100):
    """Logically delete expired facts and atomically queue vector removal."""
    with ledger._tx() as con:
        rows = con.run(
            """SELECT id,owner_id,revision FROM memory_facts
                WHERE state='ACTIVE' AND expires_at<=now()
                ORDER BY expires_at,id LIMIT :limit FOR UPDATE SKIP LOCKED""",
            limit=limit)
        for fact_id, owner, revision in rows:
            revision = int(revision) + 1
            con.run(
                """UPDATE memory_facts SET state='DELETED',revision=:r,
                       index_state='PENDING',updated_at=now() WHERE id=:i""",
                r=revision, i=fact_id)
            con.run(
                """INSERT INTO memory_events(owner_id,fact_id,action,actor,detail)
                   VALUES(:o,:i,'expire','system',(:d)::jsonb)""",
                o=owner, i=fact_id, d='{"reason":"expires_at"}')
            ledger.enqueue(
                "memory_index",
                {"kind": "memory_index", "target": "fact", "id": fact_id,
                 "owner_id": owner, "revision": revision, "action": "delete"},
                tenant=owner,
                idempotency_key="mem-index:fact:%s:%s:delete" % (fact_id, revision),
                connection=con)
        return len(rows)


def audit_index_page(ledger, target, after="", limit=100):
    """Audit a bounded PG page against Qdrant and queue guarded repairs."""
    table = _table(target)
    with ledger._tx() as con:
        rows = con.run(
            """SELECT id,owner_id,revision,content_sha256 FROM %s
                WHERE id>:after AND state='ACTIVE' AND index_state='INDEXED'
                ORDER BY id LIMIT :limit""" % table, after=after, limit=limit)
    if not rows:
        return ""
    try:
        result = ai.retrieve_points([point_id(target, row[0], row[2]) for row in rows])
        points = {str(point["id"]): point.get("payload") or {}
                  for point in result.get("result") or []}
    except ai.AiError as exc:
        if exc.status != 404:
            raise
        points = {}
    for record_id, owner, revision, digest in rows:
        payload = points.get(point_id(target, record_id, revision), {})
        if (payload.get("revision") == revision
                and payload.get("sha256") == digest
                and payload.get("owner_id") == owner
                and payload.get("record_id") == record_id):
            continue
        with ledger._tx() as con:
            changed = con.run(
                """UPDATE %s SET index_state='PENDING'
                    WHERE id=:i AND owner_id=:o AND revision=:r
                      AND state='ACTIVE' AND index_state='INDEXED'
                    RETURNING id""" % table, i=record_id, o=owner, r=revision)
            if changed:
                ledger.enqueue(
                    "memory_index",
                    {"kind": "memory_index", "target": target, "id": record_id,
                     "owner_id": owner, "revision": int(revision), "action": "upsert"},
                    tenant=owner, connection=con)
    return rows[-1][0]
