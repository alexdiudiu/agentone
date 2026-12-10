"""Serialized, retrying database initialization for API and worker startup."""
import logging
import time

from pg8000.exceptions import DatabaseError

log = logging.getLogger(__name__)

LOCK_KEY = "agentone-schema-init"
RETRYABLE = {"40001", "40P01", "55P03"}


def _sqlstate(exc):
    args = getattr(exc, "args", None)
    if args and isinstance(args[0], dict):
        return args[0].get("C") or ""
    return ""


def _retryable(exc):
    return isinstance(exc, DatabaseError) and _sqlstate(exc) in RETRYABLE


def run_startup(ledger, steps, attempts=6):
    """Run schema/init steps under one cross-replica lock.

    A rolling update can overlap DDL with jobs still committing on old pods.
    PostgreSQL may pick the startup transaction as the deadlock victim; retry
    that victim instead of crashing the container. Steps must be idempotent.
    """
    for attempt in range(1, attempts + 1):
        try:
            with ledger._tx(privileged=True) as con:
                con.run("SELECT pg_advisory_xact_lock(hashtext(:k))", k=LOCK_KEY)
                for step in steps:
                    step()
            return
        except Exception as exc:
            if attempt >= attempts or not _retryable(exc):
                raise
            delay = min(2 ** attempt, 15)
            log.warning(
                "startup schema init deferred after %s (attempt %s/%s); retry in %ss",
                _sqlstate(exc), attempt, attempts, delay)
            time.sleep(delay)
