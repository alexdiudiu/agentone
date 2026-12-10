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
import time
import uuid

from . import config
from .lifecycle import LifecycleError as PoolError

log = logging.getLogger("agentone.container_pool")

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
"""


def enabled():
    return config.CONTAINER_POOL_TARGET > 0 and bool(config.CONTAINER_POOL_TOKEN)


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
        raise PoolError("pool token required")
    if not hmac.compare_digest(str(token), str(expected)):
        raise PoolError("invalid pool token")
    return True


class ContainerPool:
    def __init__(self, ledger):
        self.ledger = ledger

    def init(self):
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-container-pool-schema'))")
            for statement in SCHEMA.strip().split(';\n'):
                if statement.strip():
                    con.run(statement)

    def register(self, pod_name, pod_ip="", profile="default"):
        pod_name = str(pod_name or "").strip()
        if not pod_name:
            raise PoolError("pod name required")
        with self.ledger._tx() as con:
            entry = con.run(
                """INSERT INTO container_pool_entries(
                       id,pod_name,pod_ip,state,expires_at,profile)
                   VALUES(:i,:p,:ip,'READY',now()+make_interval(secs => :ttl),:prf)
                   ON CONFLICT (pod_name) DO UPDATE
                     SET pod_ip=excluded.pod_ip, expires_at=excluded.expires_at,
                         updated_at=now()
                     WHERE container_pool_entries.state='READY'
                   RETURNING id""",
                i=str(uuid.uuid4()), p=pod_name, ip=str(pod_ip or "")[:64],
                ttl=int(config.CONTAINER_POOL_TTL), prf=str(profile or "default"))
            if not entry:
                raise PoolError("pod is already claimed")
        return {"pod": pod_name, "state": "READY"}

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
        (payload->>'pool_profile', defaulted to 'default')."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT COALESCE(payload->>'pool_profile','default'),count(*)
                     FROM ledger_jobs
                    WHERE state='QUEUED' AND kind='agent_turn'
                    GROUP BY 1 ORDER BY 1""")
        return {r[0]: int(r[1]) for r in rows}

    def assign(self, job_id, worker, fence, profile="default"):
        """Worker side: bind a turn to a READY pod inside one transaction."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,pod_name,pod_ip FROM container_pool_entries
                    WHERE state='READY' AND profile=:prf AND expires_at>now()
                    ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1""",
                prf=str(profile or "default"))
            if not rows:
                return None
            entry_id, pod_name, pod_ip = rows[0]
            con.run("""UPDATE container_pool_entries
                          SET state='CLAIMED', job_id=:j, delivered_at=NULL,
                              updated_at=now()
                        WHERE id=:i""", j=job_id, i=entry_id)
            self.ledger.record_runtime(job_id, "container", pod_name, worker,
                                       fence, connection=con)
            self.ledger._event(con, job_id, "pool_assigned", {"pod": pod_name})
        return {"id": entry_id, "pod": pod_name, "pod_ip": pod_ip}

    def assignment(self, pod_name):
        """Runner side: return the claimed job once, or None."""
        with self.ledger._tx() as con:
            rows = con.run(
                """SELECT id,job_id,state FROM container_pool_entries
                    WHERE pod_name=:p FOR UPDATE""", p=pod_name)
            if not rows:
                raise PoolError("pod is not registered")
            entry_id, job_id, state = rows[0]
            if state == "RETIRING":
                return {"retire": True, "job_id": None}
            if state != "CLAIMED" or not job_id:
                return None
            con.run("""UPDATE container_pool_entries SET delivered_at=now(),
                          updated_at=now() WHERE id=:i""", i=entry_id)
        return {"retire": False, "job_id": job_id}

    def done(self, pod_name, job_id):
        """Runner side: the turn finished; the entry may accept another task."""
        with self.ledger._tx() as con:
            rows = con.run(
                """UPDATE container_pool_entries
                      SET state='READY', job_id=NULL, delivered_at=NULL,
                          updated_at=now(), expires_at=now()+make_interval(secs => :ttl)
                    WHERE pod_name=:p AND state='CLAIMED' AND job_id=:j
                    RETURNING id""",
                p=pod_name, j=job_id, ttl=int(config.CONTAINER_POOL_TTL))
            if not rows:
                raise PoolError("entry is not claimed by this job")
        return {"pod": pod_name, "state": "READY"}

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
