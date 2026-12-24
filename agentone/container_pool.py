"""Single-use Container pool entries and assignment plumbing.

A pool pod registers READY; a worker assigns an agent turn to it and records
the pod as the job runtime; the runner polls for its assignment, executes the
bootstrap once, and reports done so the entry returns to READY. The pod is not
deleted by the worker, so the worker needs no delete permission in the pool
namespace. Customer credentials are only handed to the runner after claim and
are never stored on the entry.
"""
import hashlib
import hmac
import logging
import secrets
import time
import uuid

from . import config, tenant_scheduler
from .lifecycle import LifecycleError as PoolError

log = logging.getLogger("agentone.container_pool")
RECOVERY_TOKEN_FILE = "/tmp/agentone-pool-recovery/token"


class PoolDenied(PoolError):
    """Authentication or runner-identity binding failure."""


def _token_hash(token):
    return hashlib.sha256(str(token or "").encode()).hexdigest()

SCHEMA = """
CREATE TABLE IF NOT EXISTS container_pool_entries (
  id TEXT PRIMARY KEY,
  pod_name TEXT NOT NULL UNIQUE,
  pod_ip TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'READY',
  job_id TEXT,
  delivered_at TIMESTAMPTZ,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at TIMESTAMPTZ NOT NULL,
  profile TEXT NOT NULL DEFAULT 'default'
);
ALTER TABLE container_pool_entries ADD COLUMN IF NOT EXISTS profile TEXT NOT NULL DEFAULT 'default';
ALTER TABLE container_pool_entries ADD COLUMN IF NOT EXISTS runner_id TEXT;
ALTER TABLE container_pool_entries ADD COLUMN IF NOT EXISTS runner_token_hash TEXT;
ALTER TABLE container_pool_entries ADD COLUMN IF NOT EXISTS last_assigned_at TIMESTAMPTZ;
CREATE UNIQUE INDEX IF NOT EXISTS container_pool_runner_id
  ON container_pool_entries(runner_id) WHERE runner_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS container_pool_runner_token
  ON container_pool_entries(runner_token_hash) WHERE runner_token_hash IS NOT NULL;
CREATE INDEX IF NOT EXISTS container_pool_ready
  ON container_pool_entries(state, profile, created_at);
CREATE TABLE IF NOT EXISTS pool_targets (
  profile TEXT PRIMARY KEY,
  desired INT NOT NULL DEFAULT 0,
  ready INT NOT NULL DEFAULT 0,
  pending INT NOT NULL DEFAULT 0,
  weight INT NOT NULL DEFAULT 1,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE pool_targets ADD COLUMN IF NOT EXISTS weight INT NOT NULL DEFAULT 1;
ALTER TABLE pool_targets ADD COLUMN IF NOT EXISTS draining BOOLEAN NOT NULL DEFAULT FALSE;
"""


def enabled():
    if not config.CONTAINER_POOL_TOKEN:
        return False
    if getattr(config, "CONTAINER_POOL_AUTOSCALE", False):
        return True
    return config.CONTAINER_POOL_TARGET > 0


def agent_command():
    """Same bootstrap command the container worker runs."""
    code = (
        'import os,urllib.request,urllib.error\n'
        'u=os.environ["AGENTONE_DATA_URL"]+"/api/runtime/bootstrap"\n'
        't=os.environ["AGENTONE_DATA_TOKEN"]\n'
        'r=urllib.request.Request(u,headers={"Authorization":"Bearer "+t})\n'
        'try:\n'
        '    data=urllib.request.urlopen(r,timeout=30).read()\n'
        'except urllib.error.HTTPError as e:\n'
        '    print("BOOT_HTTP",e.code,e.read()[:300],"url",u,"toklen",len(t),flush=True)\n'
        '    raise\n'
        'exec(data)\n'
    )
    return ("p=python3; command -v $p >/dev/null 2>&1 || p=python; "
            "exec $p -c '" + code.replace("'", "'\\''") + "'")


def authorize(token):
    expected = config.CONTAINER_POOL_TOKEN
    if not expected or not token:
        raise PoolDenied("pool token required")
    if not hmac.compare_digest(str(token), str(expected)):
        raise PoolDenied("invalid pool token")
    return True


def matches_shared_token(token):
    expected = config.CONTAINER_POOL_TOKEN
    return bool(expected and token and hmac.compare_digest(str(token), str(expected)))


class ContainerPool:
    def __init__(self, ledger):
        self.ledger = ledger

    def init(self):
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-container-pool-schema'))")
            for statement in SCHEMA.strip().split(';\n'):
                if statement.strip():
                    con.run(statement)

    def register(self, pod_name, pod_ip="", profile="default", runner_token=None):
        """Bootstrap a new Pod runner or refresh an existing runner identity.

        The shared pool token is only accepted for the first registration of a
        Pod name.  Once registered, refreshes require the per-runner token that
        was issued to that Pod; a shared token or another runner's token can
        never overwrite or take over the entry.
        """
        pod_name = str(pod_name or "").strip()
        if not pod_name or len(pod_name) > 128:
            raise PoolError("pod name required")
        profile = str(profile or "default")
        pod_ip = str(pod_ip or "")[:64]
        if runner_token is not None:
            with self.ledger._tx() as con:
                rows = con.run(
                    """SELECT id,state,runner_id,runner_token_hash,profile
                         FROM container_pool_entries
                        WHERE pod_name=:p FOR UPDATE""", p=pod_name)
                if not rows:
                    raise PoolDenied("runner identity is not registered")
                entry_id, state, runner_id, stored_hash, stored_profile = rows[0]
                if (not stored_hash
                        or not hmac.compare_digest(_token_hash(runner_token), stored_hash)):
                    raise PoolDenied("runner identity does not match pod")
                if state == "CLAIMED":
                    raise PoolError("pod is already claimed")
                if state not in ("READY", "RETIRED"):
                    raise PoolError("pod is not available")
                con.run(
                    """UPDATE container_pool_entries
                          SET state='READY', pod_ip=:ip, updated_at=now(),
                              expires_at=now()+make_interval(secs => :ttl)
                        WHERE id=:i""",
                    i=entry_id, ip=pod_ip, ttl=int(config.CONTAINER_POOL_TTL))
            return {"pod": pod_name, "state": "READY", "runner_id": runner_id}
        runner_id = str(uuid.uuid4())
        token = secrets.token_urlsafe(32)
        with self.ledger._tx() as con:
            rows = con.run(
                """INSERT INTO container_pool_entries(
                       id,pod_name,pod_ip,state,expires_at,profile,
                       runner_id,runner_token_hash,updated_at)
                   VALUES(:i,:p,:ip,'READY',now()+make_interval(secs => :ttl),:prf,
                          :rid,:hash,now())
                   ON CONFLICT (pod_name) DO NOTHING
                   RETURNING id""",
                i=str(uuid.uuid4()), p=pod_name, ip=pod_ip,
                ttl=int(config.CONTAINER_POOL_TTL), prf=profile,
                rid=runner_id, hash=_token_hash(token))
            if not rows:
                raise PoolDenied("pod is already registered to a runner")
        return {"pod": pod_name, "state": "READY",
                "runner_id": runner_id, "runner_token": token}

    def authenticate_runner(self, token):
        """Resolve a per-runner token to its own entry; never trusts pod/job."""
        if not token:
            raise PoolDenied("runner identity required")
        digest = _token_hash(token)
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,pod_name,state,job_id,runner_id
                     FROM container_pool_entries
                    WHERE runner_token_hash=:h""", h=digest)
        if not rows:
            raise PoolDenied("invalid runner identity")
        entry_id, pod_name, state, job_id, runner_id = rows[0]
        return {"id": entry_id, "pod": pod_name, "state": state,
                "job_id": job_id, "runner_id": runner_id}

    def ready_count(self, profile="default"):
        with self.ledger._tx() as con:
            return con.run(
                """SELECT count(*) FROM container_pool_entries
                    WHERE state='READY' AND profile=:p AND expires_at>now()""",
                p=profile)[0][0]

    def desired(self, pending, cap=None):
        cap = max(1, int(cap) if cap else 4)
        return max(1, min(cap, (int(pending) + 1) // 2))

    def set_target(self, profile, desired, ready, pending, weight=1):
        with self.ledger._tx() as con:
            con.run(
                """INSERT INTO pool_targets(profile,desired,ready,pending,weight,updated_at)
                   VALUES(:p,:d,:r,:q,:w,now())
                   ON CONFLICT (profile) DO UPDATE SET
                     desired=EXCLUDED.desired, ready=EXCLUDED.ready,
                     pending=EXCLUDED.pending, weight=EXCLUDED.weight,
                     updated_at=now()""",
                p=profile, d=int(desired), r=int(ready), q=int(pending),
                w=max(1, int(weight)))

    def targets(self):
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT profile,desired,ready,pending,weight,updated_at
                     FROM pool_targets ORDER BY profile""")
        return [{'profile': r[0], 'desired': int(r[1]), 'ready': int(r[2]),
                 'pending': int(r[3]), 'weight': int(r[4]),
                 'updated_at': r[5]} for r in rows]

    def profile_pending(self):
        """QUEUED agent turns grouped by the pool profile their payload names
        (payload->>'pool_profile', defaulted to 'default').

        This is a platform capacity view across tenants, so it must not be
        filtered by one request tenant's RLS context.
        """
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT COALESCE(payload->>'pool_profile','default'),count(*)
                     FROM ledger_jobs
                    WHERE state='QUEUED' AND kind='agent_turn'
                      AND COALESCE(payload->>'runtime_kind','container')='container'
                    GROUP BY 1 ORDER BY 1""")
        return {r[0]: int(r[1]) for r in rows}

    def assign(self, job_id, worker, fence, profile="default"):
        """Worker side: bind a turn to a READY pod inside one transaction."""
        profile = str(profile or "default")
        with self.ledger._tx(privileged=True) as con:
            if not tenant_scheduler.allows_job_con(con, job_id):
                return None
            if getattr(config, "CONTAINER_POOL_AUTOSCALE", False):
                gate = con.run(
                    """SELECT draining FROM pool_targets
                        WHERE profile=:prf FOR SHARE""", prf=profile)
                if gate and gate[0][0]:
                    # Autoscaler drain protects in-flight protection: no new
                    # assignment while the profile scales down.
                    return None
            rows = con.run(
                """SELECT id,pod_name,pod_ip FROM container_pool_entries
                    WHERE state='READY' AND profile=:prf AND expires_at>now()
                    ORDER BY last_assigned_at ASC NULLS FIRST, created_at
                    FOR UPDATE LIMIT 1""",
                prf=profile)
            if not rows:
                return None
            entry_id, pod_name, pod_ip = rows[0]
            con.run("""UPDATE container_pool_entries
                          SET state='CLAIMED', job_id=:j, delivered_at=NULL,
                              last_assigned_at=now(), updated_at=now()
                        WHERE id=:i""", j=job_id, i=entry_id)
            self.ledger.record_runtime(job_id, "container", pod_name, worker,
                                       fence, connection=con)
            self.ledger._event(con, job_id, "pool_assigned", {"pod": pod_name})
        return {"id": entry_id, "pod": pod_name, "pod_ip": pod_ip}

    def assignment(self, pod_name, runner_token):
        """Runner side: return its own claimed job once, or None.

        The idle long poll deliberately reads without holding a row lock, so a
        Worker assigning another runner cannot skip a READY entry under
        SKIP LOCKED.  Delivery still updates only a still-CLAIMED own row.
        """
        if not runner_token:
            raise PoolDenied("runner identity required")
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,job_id,state,runner_token_hash
                     FROM container_pool_entries
                    WHERE pod_name=:p""", p=pod_name)
            if not rows:
                raise PoolDenied("runner identity does not match pod")
            entry_id, job_id, state, stored_hash = rows[0]
            if (not stored_hash
                    or not hmac.compare_digest(_token_hash(runner_token), stored_hash)):
                raise PoolDenied("runner identity does not match pod")
            if state == "RETIRING":
                return {"retire": True, "job_id": None}
            if state != "CLAIMED" or not job_id:
                return None
            delivered = con.run(
                """UPDATE container_pool_entries
                      SET delivered_at=now(), updated_at=now()
                    WHERE id=:i AND state='CLAIMED' AND job_id=:j
                    RETURNING id""", i=entry_id, j=job_id)
            if not delivered:
                return None
        return {"retire": False, "job_id": job_id}

    def pod_state(self, pod_name):
        """Runner heartbeat state for a pool Pod (used by recovery adapters)."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT state,job_id,
                          updated_at > now()-interval '30 seconds'
                     FROM container_pool_entries WHERE pod_name=:p""",
                p=pod_name)
        if not rows:
            return None
        state, job_id, fresh = rows[0]
        return {"state": state, "job_id": job_id, "fresh": bool(fresh)}

    def touch(self, pod_name, job_id, runner_token=None):
        """Record an active runner heartbeat for its own claimed assignment."""
        with self.ledger._tx() as con:
            if runner_token is not None:
                rows = con.run(
                    """UPDATE container_pool_entries SET updated_at=now()
                        WHERE pod_name=:p AND state='CLAIMED' AND job_id=:j
                          AND runner_token_hash=:h RETURNING id""",
                    p=pod_name, j=job_id, h=_token_hash(runner_token))
                if not rows:
                    raise PoolDenied("runner identity does not match assignment")
                return True
            rows = con.run(
                """UPDATE container_pool_entries SET updated_at=now()
                    WHERE pod_name=:p AND state='CLAIMED' AND job_id=:j
                    RETURNING id""",
                p=pod_name, j=job_id)
            if not rows:
                raise PoolError("entry is not claimed by this job")
        return True

    def claimed(self, pod_name, job_id):
        """Runner side: is this pod currently executing ``job_id``?"""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT 1 FROM container_pool_entries
                    WHERE pod_name=:p AND state='CLAIMED' AND job_id=:j""",
                p=pod_name, j=job_id)
        return bool(rows)

    def done(self, pod_name, job_id, runner_token):
        """Runner side: only the owning runner can return its entry to READY."""
        if not runner_token:
            raise PoolDenied("runner identity required")
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,state,job_id,runner_token_hash
                     FROM container_pool_entries
                    WHERE pod_name=:p FOR UPDATE""", p=pod_name)
            if not rows:
                raise PoolDenied("runner identity does not match pod")
            entry_id, state, current_job, stored_hash = rows[0]
            if (not stored_hash
                    or not hmac.compare_digest(_token_hash(runner_token), stored_hash)):
                raise PoolDenied("runner identity does not match pod")
            if state != "CLAIMED" or current_job != job_id:
                raise PoolError("entry is not claimed by this job")
            con.run(
                """UPDATE container_pool_entries
                      SET state='READY', job_id=NULL, delivered_at=NULL,
                          updated_at=now(), expires_at=now()+make_interval(secs => :ttl)
                    WHERE id=:i""", i=entry_id, ttl=int(config.CONTAINER_POOL_TTL))
        return {"pod": pod_name, "state": "READY"}

    def target(self, profile):
        """Current autoscale decision row for one profile (or None)."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT profile,desired,ready,pending,weight,updated_at,
                          draining, EXTRACT(EPOCH FROM (now()-updated_at))
                     FROM pool_targets WHERE profile=:p""", p=str(profile))
        if not rows:
            return None
        r = rows[0]
        return {"profile": r[0], "desired": int(r[1]), "ready": int(r[2]),
                "pending": int(r[3]), "weight": int(r[4]),
                "updated_at": r[5], "draining": bool(r[6]),
                "age_seconds": float(r[7]) if r[7] is not None else None}

    def claimed_count(self, profile):
        with self.ledger._tx() as con:
            return int(con.run(
                """SELECT count(*) FROM container_pool_entries
                    WHERE profile=:p AND state='CLAIMED'""",
                p=str(profile))[0][0])

    def begin_drain(self, profile):
        """Atomically stop assignments for a profile before scaling down.

        The pool_targets row lock serializes with assign()'s FOR SHARE gate:
        either a Worker assignment commits first (claimed>0, drain aborted) or
        draining=true is visible first (no new assignment can start).
        """
        profile = str(profile)
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE pool_targets SET draining=TRUE
                    WHERE profile=:p RETURNING profile""", p=profile)
            if not rows:
                return {"started": False, "reason": "no_target", "claimed": 0}
            claimed = int(con.run(
                """SELECT count(*) FROM container_pool_entries
                    WHERE profile=:p AND state='CLAIMED'""",
                p=profile)[0][0])
            if claimed:
                con.run(
                    """UPDATE pool_targets SET draining=FALSE
                        WHERE profile=:p""", p=profile)
                return {"started": False, "reason": "inflight",
                        "claimed": claimed}
        return {"started": True, "reason": None, "claimed": 0}

    def end_drain(self, profile):
        with self.ledger._tx() as con:
            con.run("""UPDATE pool_targets SET draining=FALSE
                        WHERE profile=:p""", p=str(profile))

    def clear_draining(self):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE pool_targets SET draining=FALSE
                    WHERE draining=TRUE RETURNING profile""")
        return len(rows)

    def reconcile_entries(self, profile, live_pods):
        """Mark entries for pods removed by a scale-down as RETIRED."""
        live = [str(name) for name in (live_pods or []) if name]
        with self.ledger._tx() as con:
            if live:
                rows = con.run(
                    """UPDATE container_pool_entries
                          SET state='RETIRED', updated_at=now()
                        WHERE profile=:p AND state IN ('READY','RETIRING')
                          AND NOT (pod_name = ANY(:live))
                        RETURNING pod_name""",
                    p=str(profile), live=live)
            else:
                rows = con.run(
                    """UPDATE container_pool_entries
                          SET state='RETIRED', updated_at=now()
                        WHERE profile=:p AND state IN ('READY','RETIRING')
                        RETURNING pod_name""", p=str(profile))
        return len(rows)

    def retire(self, pod_name):
        with self.ledger._tx() as con:
            con.run("""UPDATE container_pool_entries SET state='RETIRING',
                          updated_at=now() WHERE pod_name=:p""", p=pod_name)
        return {"pod": pod_name, "state": "RETIRING"}

    def expire(self):
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE container_pool_entries SET state='RETIRING',
                       updated_at=now()
                    WHERE state='READY' AND expires_at<=now() RETURNING id""")
        return len(rows)
