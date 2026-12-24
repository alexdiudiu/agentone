"""Automatic resume of failed turns that reached a safe checkpoint.

Only turns with a safe checkpoint, no existing resume, no active turn in the
session, terminal/released child tools and no UNKNOWN tool effect qualify.
Each source turn is resumed at most once (unique index on resume_of); failures
are logged and left for the owner.
"""
import logging
import time

from . import config

log = logging.getLogger("agentone.auto_resume")

CANDIDATE_SQL = """
SELECT t.id, t.session_id, t.owner_id, t.job_id
  FROM agent_turns t
  JOIN agent_sessions s ON s.id=t.session_id
 WHERE t.state='FAILED' AND t.checkpoint_safe AND t.checkpoint_seq>0
   AND s.state='ACTIVE'
   AND t.completed_at > now()-make_interval(secs => :age)
   AND NOT EXISTS (SELECT 1 FROM agent_turns r WHERE r.resume_of=t.id)
   AND NOT EXISTS (SELECT 1 FROM agent_turns a
                    WHERE a.session_id=t.session_id
                      AND a.state IN ('QUEUED','RUNNING','RECOVERING'))
   AND NOT EXISTS (
        SELECT 1 FROM ledger_jobs j
        LEFT JOIN ledger_effects e ON e.job_id=j.id AND e.effect_key='run'
         WHERE j.tenant=t.owner_id AND j.payload->>'parent_job_id'=t.job_id
           AND j.kind IN ('code_tool','browser_tool')
           AND (j.state NOT IN ('SUCCEEDED','FAILED','CANCELLED')
                OR j.release_state NOT IN ('NONE','RELEASED')
                OR (j.runtime_ref IS NOT NULL AND j.release_state<>'RELEASED')
                OR e.state IN ('PENDING','UNKNOWN')))
 ORDER BY t.completed_at DESC LIMIT :n
"""


def candidates(ledger, limit=10):
    with ledger._tx() as con:
        rows = con.run(CANDIDATE_SQL, age=config.AUTO_RESUME_MAX_AGE_SECONDS,
                       n=max(1, min(int(limit), 50)))
    return [{"turn_id": r[0], "session_id": r[1], "owner_id": r[2],
             "job_id": r[3]} for r in rows]


def run_once(ledger, product=None, store=None, limit=10):
    if not config.AUTO_RESUME_SAFE_CHECKPOINTS:
        return []
    from .product import ProductStore
    from .store import PlatformStore
    from .turn_queue import enqueue_turn
    product = product or ProductStore(ledger)
    store = store or PlatformStore(ledger)
    results = []
    for row in candidates(ledger, limit):
        try:
            session = product.get_session(row["owner_id"], row["session_id"])
            if not session:
                continue
            agent = store.get_agent(row["owner_id"], session["agent_id"])
            if not agent:
                continue
            resumed = product.resume_turn(row["owner_id"], row["turn_id"])
            if resumed.get("admission_state") == "WAITING":
                results.append({"turn": row["turn_id"],
                                "resumed": resumed["id"], "job": None,
                                "admission_state": "WAITING"})
                continue
            job = enqueue_turn(ledger, product, agent, session, resumed["id"],
                               actor="system:auto-resume")
            results.append({"turn": row["turn_id"], "resumed": resumed["id"],
                            "job": job,
                            "admission_state": resumed.get("admission_state")})
            log.info("auto-resumed turn %s as %s", row["turn_id"], resumed["id"])
        except Exception:
            # A concurrent replica or a stale candidate must not stop the pass.
            log.warning("auto-resume skipped turn %s", row["turn_id"],
                        exc_info=True)
    return results


def loop(ledger, interval=30):
    while True:
        try:
            run_once(ledger)
        except Exception:
            log.exception("auto-resume pass failed")
        time.sleep(interval)
