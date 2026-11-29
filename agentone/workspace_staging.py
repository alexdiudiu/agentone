"""Durable observation and cleanup of private RGW staging objects."""
import logging

log = logging.getLogger("agentone.workspace_staging")
BUCKET = "agentone-turn-artifacts"


def cleanup(ledger, s3, limit=10):
    with ledger._tx() as con:
        candidates = con.run(
            """SELECT object_key FROM workspace_staging
                WHERE state <> 'COMMITTED' AND next_check_at<=now()
                ORDER BY next_check_at,object_key LIMIT :n""", n=limit)
    cleaned = 0
    for (key,) in candidates:
        try:
            with ledger._tx() as con:
                rows = con.run(
                    """SELECT state FROM workspace_staging
                        WHERE object_key=:k AND state <> 'COMMITTED'
                          AND next_check_at<=now() FOR UPDATE SKIP LOCKED""", k=key)
                if not rows:
                    continue
                # Old images can commit a locator without updating the receipt.
                if con.run("SELECT 1 FROM session_file_versions WHERE object_key=:k LIMIT 1", k=key):
                    con.run("UPDATE workspace_staging SET state='COMMITTED' WHERE object_key=:k", k=key)
                    continue
                if not s3.delete(BUCKET, key):
                    raise RuntimeError("staging delete not confirmed")
                if s3.get(BUCKET, key) is not None:
                    raise RuntimeError("staging object still present")
                # Keep the locator and re-observe it. A timed-out PUT can finish
                # late, but can never publish after its receipt was cleaned.
                con.run(
                    """UPDATE workspace_staging SET state='CLEANED',last_checked_at=now(),
                           next_check_at=now()+interval '1 hour' WHERE object_key=:k""", k=key)
                cleaned += 1
        except Exception:
            log.exception("workspace staging cleanup failed")
    return cleaned


def audit_storage(ledger, s3):
    """Compare this database with shared RGW inventory without deleting unknown keys."""
    keys = s3.list(BUCKET)
    referenced = set()
    registered = set()
    for offset in range(0, len(keys), 500):
        batch = keys[offset:offset + 500]
        with ledger._tx() as con:
            referenced.update(row[0] for row in con.run(
                "SELECT DISTINCT object_key FROM session_file_versions WHERE object_key=ANY(:keys)",
                keys=batch))
            registered.update(row[0] for row in con.run(
                "SELECT object_key FROM workspace_staging WHERE object_key=ANY(:keys)", keys=batch))
    observed = set(keys)
    counts = {
        "object_count": len(observed),
        "referenced_count": len(observed & referenced),
        "registered_unreferenced_count": len((observed & registered) - referenced),
        "untracked_count": len(observed - referenced - registered),
    }
    with ledger._tx() as con:
        con.run(
            """INSERT INTO workspace_storage_audits(
                   bucket,object_count,referenced_count,registered_unreferenced_count,untracked_count)
               VALUES(:b,:object_count,:referenced_count,:registered_unreferenced_count,:untracked_count)
               ON CONFLICT(bucket) DO UPDATE SET object_count=excluded.object_count,
                 referenced_count=excluded.referenced_count,
                 registered_unreferenced_count=excluded.registered_unreferenced_count,
                 untracked_count=excluded.untracked_count,observed_at=now()""",
            b=BUCKET, **counts)
    return counts
