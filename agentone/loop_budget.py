"""Turn-local, fenced admission ledger for runtime, model and tool budgets."""
import uuid

from . import config
from .capabilities import normalize_loop
from .policy import context_sha

SCHEMA = """
CREATE TABLE IF NOT EXISTS loop_budgets (
  job_id TEXT PRIMARY KEY REFERENCES ledger_jobs(id) ON DELETE CASCADE,
  tenant_id TEXT NOT NULL,
  model_limit INT NOT NULL,
  tool_limit INT NOT NULL,
  runtime_seconds INT NOT NULL,
  started_at TIMESTAMPTZ NOT NULL,
  deadline_at TIMESTAMPTZ NOT NULL,
  finished_at TIMESTAMPTZ,
  model_used INT NOT NULL DEFAULT 0,
  tool_used INT NOT NULL DEFAULT 0,
  exhausted TEXT
);
CREATE INDEX IF NOT EXISTS loop_budget_tenant_deadline
  ON loop_budgets(tenant_id,deadline_at) WHERE finished_at IS NULL;
CREATE TABLE IF NOT EXISTS loop_budget_calls (
  job_id TEXT NOT NULL REFERENCES loop_budgets(job_id) ON DELETE CASCADE,
  tenant_id TEXT NOT NULL,
  dimension TEXT NOT NULL,
  invocation TEXT NOT NULL,
  fingerprint TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY(job_id,dimension,invocation)
);
"""


def start(con, job_id, payload, capabilities):
    """Called in the fenced Loop start transaction, after approval."""
    limits = normalize_loop((capabilities or {}).get("loop"))
    runtime_max = (payload.get("runtime_config", {}).get("lifecycle") or {}).get("max_seconds")
    duration = min(config.TASK_TIMEOUT_SECONDS,
                   int(runtime_max or config.TASK_TIMEOUT_SECONDS),
                   limits.get("timeout_seconds", config.TASK_TIMEOUT_SECONDS))
    con.run(
        """INSERT INTO loop_budgets(job_id,tenant_id,model_limit,tool_limit,
                   runtime_seconds,started_at,deadline_at,model_used,tool_used)
           SELECT :j,current_setting('app.tenant_id'),
                  LEAST(:models,prior.model_limit),LEAST(:tools,prior.tool_limit),
                  COALESCE(prior.runtime_seconds,CAST(:duration AS INTEGER)),
                  COALESCE(prior.started_at,ts),
                  LEAST(prior.deadline_at,ts+make_interval(secs => CAST(:duration AS INTEGER)),
                        to_timestamp(CAST(:legacy AS DOUBLE PRECISION))),
                  COALESCE(prior.model_used,0),COALESCE(prior.tool_used,0)
             FROM (SELECT clock_timestamp() AS ts) time_source
             LEFT JOIN agent_turns resumed ON resumed.job_id=:j
             LEFT JOIN agent_turns source ON source.id=resumed.resume_of
                                         AND source.tenant_id=resumed.tenant_id
             LEFT JOIN loop_budgets prior ON prior.job_id=source.job_id
           ON CONFLICT(job_id) DO NOTHING""",
        j=job_id, models=limits["max_model_calls"], tools=limits["max_tool_calls"],
        duration=duration, legacy=payload.get("hard_deadline_at"))
    con.run(
        """INSERT INTO loop_budget_calls(job_id,tenant_id,dimension,invocation,fingerprint,created_at)
           SELECT :j,c.tenant_id,c.dimension,
                  CASE WHEN starts_with(c.invocation,'tool-call:' || source.job_id || ':')
                       THEN 'tool-call:' || CAST(:j AS TEXT) || ':' ||
                            substr(c.invocation,length('tool-call:' || source.job_id || ':')+1)
                       ELSE c.invocation END,
                  c.fingerprint,c.created_at
             FROM agent_turns resumed
             JOIN agent_turns source ON source.id=resumed.resume_of
                                    AND source.tenant_id=resumed.tenant_id
             JOIN loop_budget_calls c ON c.job_id=source.job_id
            WHERE resumed.job_id=:j
           ON CONFLICT DO NOTHING""", j=job_id)


def deadline(ledger, job_id):
    with ledger._tx() as con:
        rows = con.run("SELECT extract(epoch FROM deadline_at) FROM loop_budgets WHERE job_id=:j",
                       j=job_id)
        return float(rows[0][0]) if rows else None


def cancel_children(ledger, con, job, owner):
    children = con.run(
        """SELECT id FROM ledger_jobs WHERE tenant=:o
              AND payload->>'parent_job_id'=:j
              AND state IN ('QUEUED','CLAIMED','RUNNING','RECOVERING')
            ORDER BY id""", o=owner, j=job)
    for child, in children:
        ledger.cancel_job(child, tenant=owner, connection=con)


def _stop(product, con, job, turn, owner, dimension):
    con.run("UPDATE loop_budgets SET exhausted=:d WHERE job_id=:j",
            d=dimension, j=job)
    product.ledger.cancel_job(job, tenant=owner, connection=con)
    cancel_children(product.ledger, con, job, owner)
    product.finish_turn_in_transaction(
        con, turn, "FAILED", error="Loop %s budget exhausted" % dimension)
    con.run("""UPDATE agent_executions SET state='FAILED',updated_at=now()
                WHERE job_id=:j AND state IN ('QUEUED','RUNNING','RECOVERING')""", j=job)


def _lock_active(con, job):
    # All writers use ledger job -> turn, including cancellation/completion.
    jobs = con.run(
        "SELECT state,fence_token FROM ledger_jobs WHERE id=:j FOR UPDATE", j=job)
    if not jobs or jobs[0][0] not in ("RUNNING", "RECOVERING"):
        return None
    turns = con.run(
        """SELECT id,owner_id FROM agent_turns WHERE job_id=:j
              AND state IN ('QUEUED','RUNNING','RECOVERING') FOR UPDATE""", j=job)
    if turns:
        return jobs[0][1], turns[0][0], turns[0][1]
    return None


def view(ledger, job):
    with ledger._tx() as con:
        rows = con.run(
            """SELECT model_limit,model_used,tool_limit,tool_used,runtime_seconds,
                      GREATEST(0,extract(epoch FROM
                          COALESCE(finished_at,clock_timestamp())-started_at)),
                      exhausted,deadline_at
                 FROM loop_budgets WHERE job_id=:j""", j=job)
    if not rows:
        return None
    ml, mu, tl, tu, runtime, elapsed, exhausted, end = rows[0]
    return {"model_limit": ml, "model_used": mu, "tool_limit": tl, "tool_used": tu,
            "runtime_seconds": runtime, "elapsed_seconds": float(elapsed),
            "exhausted": exhausted, "deadline_at": end}


def reserve(product, job, fence, dimension, invocation, data):
    """Debit one logical call. Never replay an already-admitted side effect."""
    if dimension not in ("model", "tool"):
        raise ValueError("invalid Loop budget dimension")
    key = invocation or uuid.uuid4().hex
    digest = context_sha(data)
    with product.ledger._tx() as con:
        active = _lock_active(con, job)
        if (active is None or str(active[0]) != str(fence)
                or not con.run("""SELECT 1 FROM ledger_jobs WHERE id=:j
                                    AND lease_until>clock_timestamp()""", j=job)):
            return "inactive"
        _, turn, owner = active
        rows = con.run(
            """SELECT model_used,model_limit,tool_used,tool_limit,
                      deadline_at<=clock_timestamp()
                 FROM loop_budgets WHERE job_id=:j""", j=job)
        if not rows:
            return "legacy"
        model_used, model_limit, tool_used, tool_limit, expired = rows[0]
        if expired:
            _stop(product, con, job, turn, owner, "runtime")
            return "runtime"
        prior = con.run(
            """SELECT fingerprint FROM loop_budget_calls
                WHERE job_id=:j AND dimension=:d AND invocation=:i""",
            j=job, d=dimension, i=key)
        if prior:
            return "duplicate" if prior[0][0] == digest else "conflict"
        used, limit = (model_used, model_limit) if dimension == "model" else (tool_used, tool_limit)
        if used >= limit:
            _stop(product, con, job, turn, owner, dimension)
            return dimension
        con.run(
            """INSERT INTO loop_budget_calls(job_id,tenant_id,dimension,invocation,fingerprint)
               VALUES(:j,current_setting('app.tenant_id'),:d,:i,:f)""",
            j=job, d=dimension, i=key, f=digest)
        if dimension == "model":
            con.run("UPDATE loop_budgets SET model_used=model_used+1 WHERE job_id=:j", j=job)
            con.run("""UPDATE agent_executions SET model_calls=model_calls+1,updated_at=now()
                        WHERE job_id=:j""", j=job)
        else:
            con.run("UPDATE loop_budgets SET tool_used=tool_used+1 WHERE job_id=:j", j=job)
        return "admitted"


def expire_running(product):
    with product.ledger._tx() as con:
        jobs = con.run(
            """SELECT b.job_id FROM loop_budgets b JOIN ledger_jobs j ON j.id=b.job_id
                WHERE b.finished_at IS NULL AND b.deadline_at<=clock_timestamp()
                  AND j.state IN ('RUNNING','RECOVERING') AND j.runtime_ref IS NOT NULL
                ORDER BY b.deadline_at LIMIT 100""")
    for job, in jobs:
        with product.ledger._tx() as con:
            active = _lock_active(con, job)
            if active:
                _, turn, owner = active
                _stop(product, con, job, turn, owner, "runtime")
