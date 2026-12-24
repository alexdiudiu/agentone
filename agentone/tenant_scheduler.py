"""Tenant-aware execution capacity scheduling (v72.3).

The ledger claim queue was FIFO globally; pool weights only shaped capacity
*profiles*.  This module adds the missing execution-side tenant constraints:

* effective tenant in-flight limit = min(platform
  ``ADMISSION_TENANT_MAX_INFLIGHT``, optional ``tenant_quotas.inflight_limit``);
* a runtime job occupies one tenant capacity slot from claim until runtime
  release (CLAIMED/RUNNING/RECOVERING or terminal with release pending/failed);
* fair claim chooses among eligible tenants by (active slots, least recently
  dispatched, oldest queued job), preserving per-tenant FIFO;
* the same gate re-checks capacity before any pool hit or cold runtime
  allocation and defers an over-limit claim without creating effects.
"""
import logging

from provider.task_ledger import InvalidState, LedgerError

from . import config

log = logging.getLogger("agentone.tenant_scheduler")
RUNTIME_KINDS = ("agent_turn", "byo_image_turn")
DISPATCH_LOCK_KEY = "agentone-tenant-dispatch"
SCHEMA = """
CREATE TABLE IF NOT EXISTS tenant_dispatch_state (
  tenant_id TEXT PRIMARY KEY,
  dispatch_seq BIGINT NOT NULL DEFAULT 0,
  last_dispatched_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE SEQUENCE IF NOT EXISTS agentone_tenant_dispatch_seq;
ALTER TABLE tenant_quotas ADD COLUMN IF NOT EXISTS inflight_limit INT;
"""


def init_schema(ledger):
    with ledger._tx(privileged=True) as con:
        con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-tenant-scheduler-schema'))")
        for statement in SCHEMA.strip().split(";\n"):
            if statement.strip():
                con.run(statement)


def global_limit():
    try:
        value = int(getattr(config, "ADMISSION_TENANT_MAX_INFLIGHT", 64))
    except (TypeError, ValueError):
        value = 64
    return max(1, value)


def effective_limit_value(global_ceiling, tenant_override=None):
    ceiling = max(1, int(global_ceiling))
    if tenant_override is None:
        return ceiling
    return min(ceiling, max(1, int(tenant_override)))


def effective_limits_con(con, tenants, global_ceiling=None):
    ceiling = global_limit() if global_ceiling is None else max(1, int(global_ceiling))
    tenants = list(dict.fromkeys(t for t in tenants if t))
    limits = {tenant: ceiling for tenant in tenants}
    if not tenants:
        return limits
    rows = con.run(
        """SELECT tenant_id,inflight_limit FROM tenant_quotas
            WHERE tenant_id = ANY(:t) AND inflight_limit IS NOT NULL""",
        t=tenants)
    for tenant, value in rows:
        limits[tenant] = effective_limit_value(ceiling, value)
    return limits


def effective_limit_con(con, tenant_id, global_ceiling=None):
    return effective_limits_con(con, [tenant_id], global_ceiling)[tenant_id]


def effective_limit(ledger, tenant_id):
    with ledger._tx(privileged=True) as con:
        return effective_limit_con(con, tenant_id)


def active_capacity_con(con, tenant_id):
    return int(con.run(
        """SELECT count(*) FROM ledger_jobs
            WHERE tenant_id=:t
              AND kind IN ('agent_turn','byo_image_turn')
              AND (state IN ('CLAIMED','RUNNING','RECOVERING')
                   OR (state IN ('SUCCEEDED','FAILED','CANCELLED')
                       AND release_state IN ('PENDING','FAILED')))""",
        t=tenant_id)[0][0])


def capacity_snapshot(ledger, tenant_id):
    with ledger._tx(privileged=True) as con:
        ceiling = global_limit()
        override = con.run(
            """SELECT inflight_limit FROM tenant_quotas WHERE tenant_id=:t""",
            t=tenant_id)
        override = override[0][0] if override else None
        return {
            "tenant_id": tenant_id,
            "active": active_capacity_con(con, tenant_id),
            "limit": effective_limit_value(ceiling, override),
            "global_limit": ceiling,
            "tenant_override": override,
        }


def allows_job_con(con, job_id):
    """True when this runtime job fits its tenant's effective slot limit.

    The job itself is expected to be active (CLAIMED/RUNNING), so the count
    includes it and the comparison is active <= limit.  Lowering a limit below
    already-active jobs does not kill them; it only prevents new allocations.
    """
    rows = con.run(
        "SELECT tenant_id,kind FROM ledger_jobs WHERE id=:j", j=job_id)
    if not rows:
        return True
    tenant, kind = rows[0]
    if kind not in RUNTIME_KINDS:
        return True
    limit = effective_limit_con(con, tenant)
    return active_capacity_con(con, tenant) <= limit


def check_capacity_for_job(ledger, job):
    """Atomic execution-allocation gate used before pool hit or cold create."""
    job_id = job.get("id") if isinstance(job, dict) else None
    if not job_id:
        return True
    with ledger._tx(privileged=True) as con:
        con.run("SELECT pg_advisory_xact_lock(hashtext(:k))", k=DISPATCH_LOCK_KEY)
        rows = con.run(
            "SELECT tenant_id,kind FROM ledger_jobs WHERE id=:j", j=job_id)
        if not rows:
            return True
        tenant, kind = rows[0]
        if kind not in RUNTIME_KINDS:
            return True
        limit = effective_limit_con(con, tenant)
        active = active_capacity_con(con, tenant)
        return active <= limit


def defer_claim(ledger, job_id, worker, fence, reason="tenant capacity limit"):
    """Return an unstarted claim to QUEUED without creating any effect."""
    with ledger._tx(privileged=True) as con:
        ledger._require_owner(con, job_id, worker, fence)
        effects = con.run(
            """SELECT 1 FROM ledger_effects
                WHERE job_id=:j AND state <> 'NOT_APPLIED' LIMIT 1""",
            j=job_id)
        if effects:
            raise InvalidState("cannot defer a job with recorded effects")
        rows = con.run(
            """UPDATE ledger_jobs
                  SET state='QUEUED', owner=NULL, lease_until=NULL,
                      updated_at=now()
                WHERE id=:j AND state IN ('CLAIMED','RUNNING')
                  AND owner=:w AND fence_token=:f
                RETURNING id""",
            j=job_id, w=worker, f=fence)
        if not rows:
            return False
        ledger._event(con, job_id, "tenant_deferred",
                      {"worker": worker, "reason": reason})
        return True


def select_dispatch_candidate(rows, active, limits, seqs):
    """Pure fair-selection helper.

    ``rows`` are (job_id, tenant_id, kind, created_at) oldest-per-tenant.
    Runtime queue heads of tenants at their effective limit are ineligible;
    the winner minimizes active slots, then last dispatch sequence (LRU),
    then queue-head age, then tenant id.  The selected job is always the
    tenant's oldest queued job, preserving intra-tenant FIFO.
    """
    candidates = []
    for job_id, tenant, kind, created_at in rows:
        if (kind in RUNTIME_KINDS
                and int(active.get(tenant, 0)) >= int(limits.get(tenant, 1))):
            continue
        candidates.append((
            int(active.get(tenant, 0)), int(seqs.get(tenant, 0)),
            created_at, tenant, job_id, kind,
        ))
    if not candidates:
        return None
    return min(candidates, key=lambda item: (item[0], item[1], item[2], item[3]))


def claim_fair(ledger, worker, lease_seconds=60, *, kinds=None,
               exclude_kinds=None, specific=None):
    """Claim the next fair queued job across tenants.

    Serialized by a global advisory transaction lock so concurrent Workers see
    each other's claims in the active-capacity count.  Returns the same job
    dict shape as ``Ledger.claim``.
    """
    params = {"w": worker, "lease": lease_seconds, "specific": specific}
    filters = [
        "j.state='QUEUED'",
        "(j.not_before IS NULL OR j.not_before <= now())",
    ]
    if specific is not None:
        filters.append("j.id=:specific")
    if kinds:
        placeholders = []
        for index, kind in enumerate(kinds):
            key = "kind_%d" % index
            placeholders.append(":" + key)
            params[key] = kind
        filters.append("j.kind IN (" + ",".join(placeholders) + ")")
    if exclude_kinds:
        placeholders = []
        for index, kind in enumerate(exclude_kinds):
            key = "exclude_%d" % index
            placeholders.append(":" + key)
            params[key] = kind
        filters.append("j.kind NOT IN (" + ",".join(placeholders) + ")")
    with ledger._tx(privileged=True) as con:
        con.run("SELECT pg_advisory_xact_lock(hashtext(:k))", k=DISPATCH_LOCK_KEY)
        rows = con.run(
            """SELECT DISTINCT ON (j.tenant_id)
                      j.id,j.tenant_id,j.kind,j.created_at
                 FROM ledger_jobs j
                WHERE """ + " AND ".join(filters) + """
                ORDER BY j.tenant_id,j.created_at,j.id""",
            **params)
        if not rows:
            return None
        tenants = [row[1] for row in rows]
        limits = effective_limits_con(con, tenants)
        active = {tenant: active_capacity_con(con, tenant)
                  for tenant in tenants}
        seq_rows = con.run(
            """SELECT tenant_id,dispatch_seq FROM tenant_dispatch_state
                WHERE tenant_id = ANY(:t)""", t=tenants)
        seqs = {row[0]: int(row[1]) for row in seq_rows}
        chosen = select_dispatch_candidate(rows, active, limits, seqs)
        if chosen is None:
            return None
        active_before, _, _, tenant, job_id, kind = chosen
        job = ledger.claim(worker, lease_seconds, job_id=job_id, connection=con)
        if not job:
            return None
        next_seq = con.run("SELECT nextval('agentone_tenant_dispatch_seq')")[0][0]
        con.run(
            """INSERT INTO tenant_dispatch_state(
                   tenant_id,dispatch_seq,last_dispatched_at)
               VALUES(:t,:s,now())
               ON CONFLICT (tenant_id) DO UPDATE SET
                 dispatch_seq=EXCLUDED.dispatch_seq,
                 last_dispatched_at=now()""",
            t=tenant, s=int(next_seq))
        ledger._event(con, job_id, "tenant_scheduled", {
            "tenant_id": tenant, "kind": kind,
            "active_before": int(active_before),
            "limit": int(limits.get(tenant, 1)),
            "dispatch_seq": int(next_seq),
        })
        return job
