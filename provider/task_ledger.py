"""PostgreSQL task ledger for Agent One (P1.1).

P1.1 hardening (review findings, 2026-11-20):

1. Every worker write checks that the lease is still valid. An expired lease
   fails with LeaseExpired even before the reaper runs, so a stale worker can
   neither complete nor renew by heartbeat.
2. Effects are bound to the execution generation (fence token). ``begin_effect``
   returns an explicit decision; only the caller that wins the atomic
   registration (fresh insert or NOT_APPLIED -> PENDING CAS) may call the
   external system.
3. NOT_APPLIED is always re-registered atomically as a new PENDING intent before
   the external call, so a crash between retries cannot be mistaken for "not
   called".
4. Recovery observations and resolutions are bound to ``recovery_epoch`` and the
   runtime identity, and committed with CAS; an observation from an older
   recovery round is rejected.
5. Completing a job does not claim the runtime is terminated. Success and
   release are recorded separately; failed deletion stays in a pending-reclaim
   state and is listed by ``list_unreleased``.
6. Idempotent enqueue is scoped by (tenant, kind, key) and validates the request
   hash; a different payload under the same key is an IdempotencyConflict.

External side effects still need their own idempotency keys; fencing only
rejects stale ledger writes.

Requires pg8000. DSN: postgresql://user:password@host:5432/database
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import os
import json
import queue
import threading
import time
import urllib.parse
import uuid

import pg8000.native

# Short-lived transactions dominate request latency: a fresh pg8000 connection
# costs tens of milliseconds (TCP + scram), while a pooled round-trip is ~1ms.
# Connections are exclusive while checked out, validated before reuse and
# discarded on any doubtful state; transaction semantics are unchanged.
POOL_MAX_IDLE = 8
POOL_MAX_TOTAL = 16
POOL_IDLE_SECONDS = 120.0
POOL_WAIT_SECONDS = 5.0
TENANT_ID = os.environ.get("AGENTONE_TENANT_ID", "default")
APP_ROLE = os.environ.get("AGENTONE_DB_APP_ROLE", "agentone_app")

# Request-scoped tenant for RLS.  ThreadingHTTPServer runs one handler per
# thread, so a ContextVar keeps concurrent requests from leaking each other's
# tenant.  _tx() sets app.tenant_id from this (or the explicit tenant= kwarg),
# falling back to TENANT_ID for the single-tenant default path.
_TENANT_CTX = contextvars.ContextVar("agentone_tenant", default=None)


def set_request_tenant(tenant_id):
    """Set the RLS tenant for the current request/thread."""
    return _TENANT_CTX.set(tenant_id or TENANT_ID)


def reset_request_tenant(token):
    """Clear a request-scoped tenant set by set_request_tenant."""
    try:
        _TENANT_CTX.reset(token)
    except (ValueError, LookupError):
        pass


@contextlib.contextmanager
def tenant_context(tenant_id):
    """Bind a tenant for this block, restoring the outer context on exit."""
    token = set_request_tenant(tenant_id)
    try:
        yield
    finally:
        _TENANT_CTX.reset(token)


def _effective_tenant(tenant=None):
    return tenant or _TENANT_CTX.get() or TENANT_ID

QUEUED = "QUEUED"
CLAIMED = "CLAIMED"
RUNNING = "RUNNING"
RECOVERING = "RECOVERING"
SUCCEEDED = "SUCCEEDED"
FAILED = "FAILED"
CANCELLED = "CANCELLED"

PENDING = "PENDING"
CONFIRMED = "CONFIRMED"
UNKNOWN = "UNKNOWN"
NOT_APPLIED = "NOT_APPLIED"

RELEASE_NONE = "NONE"
RELEASE_PENDING = "PENDING"
RELEASE_RELEASED = "RELEASED"
RELEASE_FAILED = "FAILED"

CALL = "CALL"
OWNED_DUPLICATE = "OWNED_DUPLICATE"
BUSY = "BUSY"
OBSERVE = "OBSERVE"
DONE = "DONE"

SCHEMA = """
CREATE TABLE IF NOT EXISTS ledger_jobs (
  id TEXT PRIMARY KEY,
  tenant TEXT NOT NULL DEFAULT 'default',
  kind TEXT NOT NULL,
  payload JSONB NOT NULL DEFAULT '{}'::jsonb,
  request_hash TEXT NOT NULL,
  state TEXT NOT NULL,
  owner TEXT,
  lease_until TIMESTAMPTZ,
  fence_token BIGINT NOT NULL DEFAULT 0,
  recovery_epoch BIGINT NOT NULL DEFAULT 0,
  attempts INT NOT NULL DEFAULT 0,
  runtime_kind TEXT,
  runtime_ref TEXT,
  runtime_state TEXT NOT NULL DEFAULT 'none',
  release_state TEXT NOT NULL DEFAULT 'NONE',
  release_error TEXT,
  idempotency_key TEXT,
  not_before TIMESTAMPTZ,
  recovery_resolution TEXT,
  result JSONB,
  last_error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ledger_jobs_idem
  ON ledger_jobs(tenant, kind, idempotency_key) WHERE idempotency_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ledger_jobs_claimable ON ledger_jobs(state, created_at);
CREATE INDEX IF NOT EXISTS ledger_jobs_expiry ON ledger_jobs(state, lease_until);
CREATE INDEX IF NOT EXISTS ledger_jobs_release ON ledger_jobs(release_state);

CREATE TABLE IF NOT EXISTS ledger_effects (
  job_id TEXT NOT NULL REFERENCES ledger_jobs(id) ON DELETE CASCADE,
  effect_key TEXT NOT NULL,
  request_hash TEXT NOT NULL,
  state TEXT NOT NULL,
  fence_token BIGINT NOT NULL,
  owner TEXT,
  response JSONB,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (job_id, effect_key)
);

CREATE TABLE IF NOT EXISTS ledger_observations (
  id BIGSERIAL PRIMARY KEY,
  job_id TEXT NOT NULL,
  recovery_epoch BIGINT NOT NULL,
  runtime_ref TEXT,
  alive BOOLEAN,
  note TEXT,
  at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ledger_events (
  id BIGSERIAL PRIMARY KEY,
  job_id TEXT NOT NULL,
  event TEXT NOT NULL,
  detail JSONB,
  at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""

RESET = """
DROP TABLE IF EXISTS ledger_events, ledger_observations, ledger_effects, ledger_jobs CASCADE
"""


class LedgerError(Exception):
    pass


class StaleFence(LedgerError):
    """Owner/fence no longer owns the job."""


class LeaseExpired(LedgerError):
    """Owner/fence still match, but the lease window has closed.

    The worker must stop; it may not complete, renew or write effects until the
    job is recovered by a new generation.
    """


class InvalidState(LedgerError):
    pass


class StaleObservation(LedgerError):
    """Observation/resolution belongs to a different recovery epoch or runtime."""


class EffectConflict(LedgerError):
    """Same effect key reused with a different request."""


class IdempotencyConflict(LedgerError):
    """Same enqueue key reused with a different payload."""


def ensure_test_database(name, allow=None):
    """Refuse destructive test setup against a non-test database.

    This is a code check, not a documentation note: tests call it before any
    TRUNCATE/DROP.
    """
    if allow:
        return name
    if not str(name).endswith("_test"):
        raise RuntimeError(
            "refusing to run destructive ledger tests against database %r; "
            "the database name must end with '_test'" % (name,)
        )
    return name


def _canonical(payload):
    return json.dumps(payload or {}, sort_keys=True, separators=(",", ":"), default=str)


def _hash(payload_json):
    return hashlib.sha256(payload_json.encode()).hexdigest()


def parse_dsn(dsn):
    parsed = urllib.parse.urlsplit(dsn)
    if parsed.scheme not in ("postgresql", "postgres"):
        raise ValueError("expected postgresql:// DSN")
    database = parsed.path.lstrip("/")
    if not database:
        raise ValueError("DSN is missing a database name")
    return {
        "user": urllib.parse.unquote(parsed.username or ""),
        "password": urllib.parse.unquote(parsed.password or ""),
        "host": parsed.hostname or "127.0.0.1",
        "port": parsed.port or 5432,
        "database": database,
    }


class Ledger:
    def __init__(self, dsn=None, **kwargs):
        params = parse_dsn(dsn) if dsn else {}
        params.update(kwargs)
        self.params = params
        self._pool = queue.LifoQueue(maxsize=POOL_MAX_IDLE)
        self._pool_idle_seconds = POOL_IDLE_SECONDS
        self._slots = threading.BoundedSemaphore(POOL_MAX_TOTAL)
        self._live = set()
        self._live_lock = threading.Lock()

    # ---------------------------------------------------------------- plumbing
    def _new_connection(self):
        return pg8000.native.Connection(**self.params)

    def _connect(self):
        if not self._slots.acquire(timeout=POOL_WAIT_SECONDS):
            raise LedgerError("database connection pool exhausted")
        try:
            con = self._new_connection()
        except BaseException:
            self._slots.release()
            raise
        with self._live_lock:
            self._live.add(id(con))
        return con

    def _drop(self, con):
        """Close a connection exactly once and return its total-pool slot."""
        release = False
        with self._live_lock:
            if id(con) in self._live:
                self._live.discard(id(con))
                release = True
        with contextlib.suppress(Exception):
            con.close()
        if release:
            self._slots.release()

    def _checkout(self):
        while True:
            try:
                con, stamp = self._pool.get_nowait()
            except queue.Empty:
                return self._connect()
            if time.monotonic() - stamp > self._pool_idle_seconds:
                self._drop(con)
                continue
            try:
                con.run("SELECT 1")
                # pg8000 starts a transaction on the validation statement;
                # ending it prevents a later _tx from reading a stale snapshot.
                with contextlib.suppress(Exception):
                    con.run("COMMIT")
                return con
            except Exception:
                # A half-closed or server-expired connection is never reused.
                self._drop(con)

    def _checkin(self, con):
        try:
            self._pool.put_nowait((con, time.monotonic()))
        except queue.Full:
            self._drop(con)

    @contextlib.contextmanager
    def _tx(self, privileged=False, tenant=None):
        con = self._checkout()
        try:
            try:
                # Clear any transaction left by validation/previous use so this
                # transaction takes a fresh snapshot.
                with contextlib.suppress(Exception):
                    con.run("ROLLBACK")
                con.run("BEGIN")
            except Exception:
                # BEGIN performs no work, so one transparent reconnect is safe.
                self._drop(con)
                con = self._connect()
                con.run("BEGIN")
            con.run("SELECT set_config('app.tenant_id', :t, true)", t=_effective_tenant(tenant))
            if not privileged and APP_ROLE:
                con.run('SET LOCAL ROLE "%s"' % APP_ROLE)
            yield con
            con.run("COMMIT")
        except BaseException:
            rolled_back = False
            try:
                con.run("ROLLBACK")
                rolled_back = True
            except Exception:
                pass
            if rolled_back:
                self._checkin(con)
            else:
                self._drop(con)
            raise
        else:
            self._checkin(con)

    def current_database(self):
        with self._tx() as con:
            return con.run("SELECT current_database()")[0][0]

    def _event(self, con, job_id, event, detail=None):
        con.run(
            "INSERT INTO ledger_events(job_id,event,detail,tenant_id) SELECT id,:e,(:d)::jsonb,tenant_id FROM ledger_jobs WHERE id=:j",
            j=job_id, e=event, d=json.dumps(detail or {}),
        )

    def init_schema(self, reset=False):
        with self._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-ledger-schema'))")
            if reset:
                con.run(RESET)
            for statement in SCHEMA.strip().split(";\n"):
                if statement.strip():
                    con.run(statement)
            # Deferred import keeps provider usable without the agentone
            # package while still recording the tenant boundary.
            try:
                from agentone import tenancy
                tenancy.ensure_columns(con, tenancy.LEDGER_TABLES)
                tenancy.enable_rls(con)
                tenancy.ensure_app_role(con)
            except ImportError:
                pass

    # ------------------------------------------------------------------- queue
    def enqueue(self, kind, payload=None, idempotency_key=None, tenant="default",
                request_hash=None, *, connection=None):
        payload_json = _canonical(payload)
        request_hash = request_hash or _hash(payload_json)
        with (contextlib.nullcontext(connection) if connection is not None else self._tx()) as con:
            rows = con.run(
                """INSERT INTO ledger_jobs(id,tenant,kind,payload,request_hash,state,idempotency_key,tenant_id)
                   VALUES(:id,:t,:kind,(:payload)::jsonb,:hash,'QUEUED',:idem,current_setting('app.tenant_id'))
                   ON CONFLICT (tenant,kind,idempotency_key)
                     WHERE idempotency_key IS NOT NULL
                   DO NOTHING
                   RETURNING id""",
                id=str(uuid.uuid4()), t=tenant, kind=kind,
                payload=payload_json, hash=request_hash, idem=idempotency_key,
            )
            if rows:
                return rows[0][0]
            rows = con.run(
                """SELECT id,request_hash FROM ledger_jobs
                    WHERE tenant=:t AND kind=:k AND idempotency_key=:i""",
                t=tenant, k=kind, i=idempotency_key,
            )
            if not rows:
                raise LedgerError("idempotent enqueue lost its row")
            job_id, stored_hash = rows[0]
            if stored_hash != request_hash:
                raise IdempotencyConflict(
                    "enqueue key %s/%s/%s reused with a different payload"
                    % (tenant, kind, idempotency_key)
                )
            return job_id

    def claim(self, worker, lease_seconds=60, *, job_id=None, connection=None,
              kinds=None, exclude_kinds=None, across_tenants=False):
        """Atomically claim one QUEUED job; increments the fence token.

        ``kinds``/``exclude_kinds`` let a dedicated tool consumer reserve
        capacity without starving parent turns (and vice versa).
        """
        params = {'w': worker, 'lease': lease_seconds, 'specific': job_id}
        filters = []
        if kinds:
            placeholders = []
            for index, kind in enumerate(kinds):
                key = 'kind_%d' % index
                placeholders.append(':' + key)
                params[key] = kind
            filters.append('AND kind IN (' + ','.join(placeholders) + ')')
        if exclude_kinds:
            placeholders = []
            for index, kind in enumerate(exclude_kinds):
                key = 'exclude_%d' % index
                placeholders.append(':' + key)
                params[key] = kind
            filters.append('AND kind NOT IN (' + ','.join(placeholders) + ')')
        kind_filter = ' '.join(filters)
        with (contextlib.nullcontext(connection) if connection is not None else self._tx(privileged=across_tenants)) as con:
            rows = con.run(
                """WITH candidate AS (
                     SELECT id FROM ledger_jobs
                      WHERE state='QUEUED'
                        AND (CAST(:specific AS TEXT) IS NULL OR id=:specific)
                        AND (not_before IS NULL OR not_before <= now())
                        """ + kind_filter + """
                      ORDER BY created_at
                      FOR UPDATE SKIP LOCKED
                      LIMIT 1
                   )
                   UPDATE ledger_jobs j
                      SET state='CLAIMED', owner=:w,
                          lease_until=now()+make_interval(secs => :lease),
                          fence_token=j.fence_token+1,
                          attempts=j.attempts+1,
                          recovery_resolution=NULL,
                          updated_at=now()
                     FROM candidate c
                    WHERE j.id=c.id
                RETURNING j.id,j.kind,j.state,j.owner,j.fence_token,j.attempts,j.payload,j.tenant,j.tenant_id""",
                **params,
            )
            if not rows:
                return None
            row = rows[0]
            self._event(con, row[0], "claimed", {"worker": worker, "fence": row[4]})
            return {
                "id": row[0], "kind": row[1], "state": row[2],
                "owner": row[3], "fence_token": row[4],
                "attempts": row[5], "payload": row[6], "tenant": row[7], "tenant_id": row[8],
            }

    # ------------------------------------------------------------------ worker
    def _require_owner(self, con, job_id, worker, fence):
        """Lock the job and verify owner, fence, state AND a live lease."""
        rows = con.run(
            """SELECT state,owner,fence_token,lease_until,now()
                 FROM ledger_jobs WHERE id=:j FOR UPDATE""",
            j=job_id,
        )
        if not rows:
            raise InvalidState("job %s not found" % job_id)
        state, owner, token, lease_until, now = rows[0]
        if state == RECOVERING:
            raise StaleFence("job %s is RECOVERING; lease was reaped" % job_id)
        if state not in (CLAIMED, RUNNING):
            raise InvalidState("job %s is %s, not CLAIMED/RUNNING" % (job_id, state))
        if owner != worker or int(token) != int(fence):
            raise StaleFence(
                "job %s is owned by %r fence %s; caller %r fence %s"
                % (job_id, owner, token, worker, fence)
            )
        if lease_until is None or lease_until <= now:
            raise LeaseExpired(
                "job %s lease expired at %s (now %s); worker must stop"
                % (job_id, lease_until, now)
            )
        return rows[0]

    def _guarded_update(self, con, job_id, worker, fence, sql_tail, **params):
        self._require_owner(con, job_id, worker, fence)
        rows = con.run(
            "UPDATE ledger_jobs SET updated_at=now(), " + sql_tail +
            " WHERE id=:j AND owner=:w AND fence_token=:f "
            "AND lease_until IS NOT NULL AND lease_until > now() RETURNING id",
            j=job_id, w=worker, f=fence, **params,
        )
        if not rows:  # lease closed between the check and the update
            raise LeaseExpired("job %s lease closed during update" % job_id)
        return True

    def start(self, job_id, worker, fence, *, connection=None):
        with (contextlib.nullcontext(connection) if connection is not None else self._tx()) as con:
            ok = self._guarded_update(con, job_id, worker, fence, "state='RUNNING'")
            self._event(con, job_id, "started", {"worker": worker, "fence": fence})
            return ok

    def check_lease(self, job_id, worker, fence):
        """Read-only lease check for cooperative guards between writes."""
        try:
            with self._tx() as con:
                self._require_owner(con, job_id, worker, fence)
            return True
        except (LeaseExpired, StaleFence, InvalidState, LedgerError):
            return False

    def park_for_approval(self, job_id, worker, fence, *, connection):
        """Release an unstarted claim without making the job claimable."""
        state, *_ = self._require_owner(connection, job_id, worker, fence)
        if state != CLAIMED or connection.run(
                "SELECT 1 FROM ledger_effects WHERE job_id=:j AND state<>'NOT_APPLIED' LIMIT 1", j=job_id):
            raise InvalidState("only a claim without effects can wait for approval")
        self._guarded_update(
            connection, job_id, worker, fence,
            "state='QUEUED', owner=NULL, lease_until=NULL, not_before='infinity'")
        self._event(connection, job_id, "approval_waiting")

    def release_approval_wait(self, job_id, *, connection):
        rows = connection.run(
            """UPDATE ledger_jobs SET not_before=NULL,updated_at=now()
                 WHERE id=:j AND state='QUEUED' AND not_before='infinity'
                 RETURNING id""", j=job_id)
        if rows:
            self._event(connection, job_id, "approval_requeued")
        return bool(rows)

    def heartbeat(self, job_id, worker, fence, lease_seconds=60):
        with self._tx() as con:
            return self._guarded_update(
                con, job_id, worker, fence,
                "lease_until=now()+make_interval(secs => :lease)",
                lease=lease_seconds,
            )

    def record_runtime(self, job_id, kind, ref, worker, fence, *, connection=None):
        with (contextlib.nullcontext(connection) if connection is not None else self._tx()) as con:
            ok = self._guarded_update(
                con, job_id, worker, fence,
                "runtime_kind=:k, runtime_ref=:r, runtime_state='alive'",
                k=kind, r=ref,
            )
            self._event(con, job_id, "runtime_recorded", {"kind": kind, "ref": ref})
            return ok

    def complete(self, job_id, worker, fence, result=None):
        """Mark the job succeeded. Does NOT claim the runtime is gone."""
        with self._tx() as con:
            ok = self._guarded_update(
                con, job_id, worker, fence,
                """state='SUCCEEDED', lease_until=NULL, result=(:r)::jsonb,
                   release_state=CASE WHEN runtime_ref IS NOT NULL
                                      THEN 'PENDING' ELSE 'NONE' END""",
                r=json.dumps(result or {}),
            )
            self._event(con, job_id, "succeeded", {"worker": worker, "fence": fence})
            return ok

    def fail(self, job_id, worker, fence, error):
        with self._tx() as con:
            ok = self._guarded_update(
                con, job_id, worker, fence,
                """state='FAILED', last_error=:e, lease_until=NULL,
                   release_state=CASE WHEN runtime_ref IS NOT NULL
                                      THEN 'PENDING' ELSE 'NONE' END""",
                e=str(error),
            )
            self._event(con, job_id, "failed", {"error": str(error)})
            return ok

    # ---------------------------------------------------------------- recovery
    def expire_leases(self):
        """Move expired CLAIMED/RUNNING jobs to RECOVERING (never QUEUED).

        Increments recovery_epoch so observations from the previous round are
        rejected. PENDING effects become UNKNOWN.
        """
        with self._tx() as con:
            rows = con.run(
                """UPDATE ledger_jobs
                      SET state='RECOVERING', recovery_epoch=recovery_epoch+1,
                          updated_at=now()
                    WHERE state IN ('CLAIMED','RUNNING')
                      AND lease_until IS NOT NULL AND lease_until < now()
                RETURNING id,recovery_epoch"""
            )
            moved = [(r[0], r[1]) for r in rows]
            if moved:
                ids = [m[0] for m in moved]
                con.run(
                    """UPDATE ledger_effects e SET state='UNKNOWN', updated_at=now()
                         FROM ledger_jobs j
                        WHERE e.job_id=j.id AND e.state='PENDING'
                          AND j.id = ANY(:ids)""",
                    ids=ids,
                )
                for job_id, epoch in moved:
                    self._event(con, job_id, "lease_expired", {"recovery_epoch": epoch})
            return [m[0] for m in moved]

    def record_observation(self, job_id, recovery_epoch, runtime_kind, runtime_ref,
                           alive, note=None):
        """Record an observation that a specific runtime exists or is gone.

        ``alive`` must be exactly True or False. Unknown outcomes use
        record_unknown_observation() and are never interpreted as "gone".
        The recorded runtime_ref is never overwritten with a different one.
        Returns the observation id, which resolve_recovery() must present.
        """
        if alive is not True and alive is not False:
            raise InvalidState(
                "alive must be True or False; use record_unknown_observation() "
                "for an unknown runtime"
            )
        if alive is True and not runtime_ref:
            raise InvalidState("an alive observation must identify runtime_ref")
        with self._tx() as con:
            rows = con.run(
                """UPDATE ledger_jobs
                      SET runtime_kind=:k,
                          runtime_ref=COALESCE(runtime_ref, :r::text),
                          runtime_state=:s, updated_at=now()
                    WHERE id=:j AND state='RECOVERING' AND recovery_epoch=:e
                      AND (:r::text IS NULL OR runtime_ref IS NULL OR runtime_ref = :r::text)
                RETURNING id""",
                j=job_id, k=runtime_kind, r=runtime_ref,
                s="alive" if alive else "terminated", e=recovery_epoch,
            )
            if not rows:
                raise StaleObservation(
                    "observation for job %s epoch %s runtime %r is stale, "
                    "conflicts with the recorded runtime, or job is not RECOVERING"
                    % (job_id, recovery_epoch, runtime_ref)
                )
            obs = con.run(
                """INSERT INTO ledger_observations
                       (job_id,recovery_epoch,runtime_ref,alive,note,tenant_id)
                   VALUES(:j,:e,:r,:a,:n,current_setting('app.tenant_id')) RETURNING id""",
                j=job_id, e=recovery_epoch, r=runtime_ref, a=bool(alive), n=note,
            )
            self._event(con, job_id, "runtime_observed",
                        {"recovery_epoch": recovery_epoch, "ref": runtime_ref,
                         "alive": True if alive else False})
            return obs[0][0]

    def record_unknown_observation(self, job_id, recovery_epoch, runtime_ref=None,
                                   note=None):
        """Record that the reconciler could not determine the runtime outcome.

        Stored with alive=NULL and runtime_state='unknown'; it can never be
        read as "terminated" and it keeps the reclaim obligation.
        """
        with self._tx() as con:
            rows = con.run(
                """UPDATE ledger_jobs
                      SET runtime_ref=COALESCE(runtime_ref, :r::text),
                          runtime_state='unknown', updated_at=now()
                    WHERE id=:j AND state='RECOVERING' AND recovery_epoch=:e
                      AND (:r::text IS NULL OR runtime_ref IS NULL OR runtime_ref = :r::text)
                RETURNING id""",
                j=job_id, r=runtime_ref, e=recovery_epoch,
            )
            if not rows:
                raise StaleObservation(
                    "unknown observation for job %s epoch %s is stale, "
                    "conflicts with the recorded runtime, or job is not RECOVERING"
                    % (job_id, recovery_epoch)
                )
            obs = con.run(
                """INSERT INTO ledger_observations
                       (job_id,recovery_epoch,runtime_ref,alive,note,tenant_id)
                   VALUES(:j,:e,:r,NULL,:n,current_setting('app.tenant_id')) RETURNING id""",
                j=job_id, e=recovery_epoch, r=runtime_ref, n=note,
            )
            self._event(con, job_id, "runtime_unknown",
                        {"recovery_epoch": recovery_epoch, "ref": runtime_ref})
            return obs[0][0]

    def resolve_recovery(self, job_id, resolution, observation_id, worker=None,
                         lease_seconds=60, note=None):
        """Finish RECOVERING from a persisted observation.

        The observation id pins the recovery epoch and the runtime identity, so
        an old reconciler's finding cannot be applied to a later round.
        * adopt                  -> the observation must say alive=True
        * terminate_then_requeue -> the observation must say alive=False
        * fail                   -> any observation; a live or unknown runtime
                                    keeps release_state=PENDING (reclaim owed)
        """
        if resolution not in ("adopt", "terminate_then_requeue", "fail"):
            raise InvalidState("unknown resolution %r" % (resolution,))
        with self._tx() as con:
            obs = con.run(
                """SELECT job_id,recovery_epoch,runtime_ref,alive
                     FROM ledger_observations WHERE id=:o FOR UPDATE""",
                o=observation_id,
            )
            if not obs:
                raise InvalidState("observation %s not found" % (observation_id,))
            obs_job, obs_epoch, obs_ref, alive = obs[0]
            if obs_job != job_id:
                raise StaleObservation(
                    "observation %s belongs to job %s, not %s"
                    % (observation_id, obs_job, job_id)
                )

            rows = con.run(
                """SELECT state,recovery_epoch,runtime_ref,runtime_kind
                     FROM ledger_jobs WHERE id=:j FOR UPDATE""", j=job_id,
            )
            if not rows:
                raise InvalidState("job %s not found" % job_id)
            state, epoch, ref, kind = rows[0]
            if state != RECOVERING:
                raise InvalidState("job %s is %s, not RECOVERING" % (job_id, state))
            if int(epoch) != int(obs_epoch):
                raise StaleObservation(
                    "observation %s is from epoch %s but job is at epoch %s"
                    % (observation_id, obs_epoch, epoch)
                )
            if obs_ref is not None and ref is not None and obs_ref != ref:
                raise StaleObservation(
                    "observation %s is for runtime %r, job records %r"
                    % (observation_id, obs_ref, ref)
                )

            if resolution == "adopt":
                if alive is not True:
                    raise InvalidState(
                        "adopt requires an observation with alive=True"
                    )
                if not worker:
                    raise InvalidState("adopt requires a worker id")
                rows = con.run(
                    """UPDATE ledger_jobs
                          SET state='RUNNING', owner=:w,
                              lease_until=now()+make_interval(secs => :lease),
                              fence_token=fence_token+1,
                              recovery_resolution='adopt',
                              runtime_state='alive', updated_at=now()
                        WHERE id=:j
                    RETURNING fence_token,attempts""",
                    j=job_id, w=worker, lease=lease_seconds,
                )
                con.run(
                    """UPDATE ledger_effects SET state='UNKNOWN', updated_at=now()
                        WHERE job_id=:j AND state='PENDING'""", j=job_id,
                )
                fence, attempts = rows[0]
                self._event(con, job_id, "recovery_adopted",
                            {"worker": worker, "fence": fence,
                             "observation": observation_id, "note": note})
                return {"state": RUNNING, "owner": worker,
                        "fence_token": fence, "attempts": attempts}

            if resolution == "terminate_then_requeue":
                if alive is not False:
                    raise InvalidState(
                        "terminate_then_requeue requires an observation with alive=False"
                    )
                con.run(
                    """UPDATE ledger_jobs
                          SET state='QUEUED', owner=NULL, lease_until=NULL,
                              runtime_ref=NULL, runtime_state='terminated',
                              release_state=CASE WHEN release_state='PENDING'
                                                 THEN 'RELEASED' ELSE release_state END,
                              recovery_resolution='terminate_then_requeue',
                              updated_at=now()
                        WHERE id=:j""", j=job_id,
                )
                self._event(con, job_id, "recovery_requeued",
                            {"observation": observation_id, "note": note})
                return {"state": QUEUED}

            # fail: a live or unknown runtime still needs reclaiming, and the
            # terminal state must not hide that responsibility.
            if alive is False:
                release_state = RELEASE_RELEASED if ref else RELEASE_NONE
                runtime_state = "terminated"
            else:
                release_state = RELEASE_PENDING
                runtime_state = "alive" if alive is True else "unknown"
            con.run(
                """UPDATE ledger_jobs
                      SET state='FAILED', owner=NULL, lease_until=NULL,
                          recovery_resolution='fail', release_state=:rel,
                          runtime_state=:rs, updated_at=now()
                    WHERE id=:j""",
                j=job_id, rel=release_state, rs=runtime_state,
            )
            self._event(con, job_id, "recovery_failed",
                        {"observation": observation_id, "runtime_state": runtime_state,
                         "release_state": release_state, "note": note})
            return {"state": FAILED, "release_state": release_state}

    # ---------------------------------------------------------- release (new)
    def release_succeeded(self, job_id, runtime_ref=None):
        """Confirm the runtime was actually deleted. Only now is it terminated."""
        with self._tx() as con:
            rows = con.run(
                """SELECT state,release_state,runtime_ref FROM ledger_jobs
                    WHERE id=:j FOR UPDATE""", j=job_id,
            )
            if not rows:
                raise InvalidState("job %s not found" % job_id)
            state, release_state, ref = rows[0]
            if state not in (SUCCEEDED, FAILED, CANCELLED):
                raise InvalidState("job %s is %s; release only after terminal state"
                                   % (job_id, state))
            if release_state not in (RELEASE_PENDING, RELEASE_FAILED):
                raise InvalidState("job %s release_state is %s" % (job_id, release_state))
            if runtime_ref is not None and ref is not None and ref != runtime_ref:
                raise InvalidState("release ref %r does not match job ref %r"
                                   % (runtime_ref, ref))
            con.run(
                """UPDATE ledger_jobs
                      SET release_state='RELEASED', runtime_state='terminated',
                          release_error=NULL, updated_at=now()
                    WHERE id=:j""", j=job_id,
            )
            self._event(con, job_id, "released", {"ref": ref})
            return True

    def release_failed(self, job_id, error):
        """Deletion failed: keep a pending-reclaim state, do not mark terminated."""
        with self._tx() as con:
            rows = con.run(
                """UPDATE ledger_jobs
                      SET release_state='FAILED', release_error=:e, updated_at=now()
                    WHERE id=:j AND state IN ('SUCCEEDED','FAILED','CANCELLED')
                      AND release_state IN ('PENDING','FAILED')
                RETURNING id""", j=job_id, e=str(error),
            )
            if not rows:
                raise InvalidState("job %s is not awaiting release" % job_id)
            self._event(con, job_id, "release_failed", {"error": str(error)})
            return True

    def runtime_has_active_owner(self, kind, ref, *, across_tenants=False):
        with self._tx(privileged=across_tenants) as con:
            return bool(con.run(
                """SELECT id FROM ledger_jobs WHERE runtime_kind=:k AND runtime_ref=:r
                    AND (state IN ('CLAIMED','RUNNING','RECOVERING')
                         OR release_state IN ('PENDING','FAILED')) LIMIT 1""", k=kind, r=ref))

    def list_unreleased(self):
        with self._tx() as con:
            return con.run(
                """SELECT id,runtime_kind,runtime_ref,release_state,release_error
                     FROM ledger_jobs
                    WHERE release_state IN ('PENDING','FAILED')
                    ORDER BY updated_at"""
            )

    # ----------------------------------------------------------------- effects
    def begin_effect(self, job_id, effect_key, request_hash, worker, fence):
        """Register intent before the external call and return a decision.

        CALL            -> this caller won the registration; call exactly once.
        OWNED_DUPLICATE -> same generation already registered; do not call again.
        BUSY            -> another generation/owner has a PENDING registration.
        OBSERVE         -> outcome unknown; reconcile before retrying.
        DONE            -> already confirmed; skip.
        """
        with self._tx() as con:
            self._require_owner(con, job_id, worker, fence)
            rows = con.run(
                """SELECT state,request_hash,fence_token,owner
                     FROM ledger_effects
                    WHERE job_id=:j AND effect_key=:k FOR UPDATE""",
                j=job_id, k=effect_key,
            )
            if not rows:
                con.run(
                    """INSERT INTO ledger_effects
                           (job_id,effect_key,request_hash,state,fence_token,owner,tenant_id)
                       VALUES(:j,:k,:h,'PENDING',:f,:w,current_setting('app.tenant_id'))""",
                    j=job_id, k=effect_key, h=request_hash, f=fence, w=worker,
                )
                self._event(con, job_id, "effect_intent",
                            {"key": effect_key, "generation": fence})
                return {"decision": CALL, "state": PENDING}

            state, stored_hash, effect_fence, effect_owner = rows[0]
            if stored_hash != request_hash:
                raise EffectConflict(
                    "effect %s/%s reused with a different request" % (job_id, effect_key)
                )
            if state == CONFIRMED:
                return {"decision": DONE, "state": state}
            if state == UNKNOWN:
                return {"decision": OBSERVE, "state": state}
            if state == PENDING:
                if effect_owner == worker and int(effect_fence) == int(fence):
                    return {"decision": OWNED_DUPLICATE, "state": state}
                return {"decision": BUSY, "state": state}
            if state == NOT_APPLIED:
                # Atomic re-registration for the current generation. Only one
                # caller can win; the loser must not issue the external call.
                updated = con.run(
                    """UPDATE ledger_effects
                          SET state='PENDING', fence_token=:f, owner=:w, updated_at=now()
                        WHERE job_id=:j AND effect_key=:k AND state='NOT_APPLIED'
                          AND fence_token < :f
                    RETURNING state""",
                    j=job_id, k=effect_key, f=fence, w=worker,
                )
                if updated:
                    self._event(con, job_id, "effect_reintent",
                                {"key": effect_key, "generation": fence})
                    return {"decision": CALL, "state": PENDING}
                rows = con.run(
                    "SELECT state,fence_token,owner FROM ledger_effects "
                    "WHERE job_id=:j AND effect_key=:k",
                    j=job_id, k=effect_key,
                )
                state, effect_fence, effect_owner = rows[0]
                if state == PENDING and effect_owner == worker and int(effect_fence) == int(fence):
                    return {"decision": OWNED_DUPLICATE, "state": state}
                return {"decision": BUSY, "state": state}
            raise InvalidState("effect %s/%s has unknown state %s"
                               % (job_id, effect_key, state))

    def confirm_effect(self, job_id, effect_key, worker, fence, response=None):
        with self._tx() as con:
            self._require_owner(con, job_id, worker, fence)
            rows = con.run(
                """UPDATE ledger_effects
                      SET state='CONFIRMED', response=(:r)::jsonb, updated_at=now()
                    WHERE job_id=:j AND effect_key=:k
                      AND state='PENDING' AND owner=:w AND fence_token=:f
                RETURNING state""",
                j=job_id, k=effect_key, w=worker, f=fence,
                r=json.dumps(response or {}),
            )
            if rows:
                self._event(con, job_id, "effect_confirmed", {"key": effect_key})
                return True
            rows = con.run(
                "SELECT state,owner,fence_token FROM ledger_effects "
                "WHERE job_id=:j AND effect_key=:k", j=job_id, k=effect_key,
            )
            if not rows:
                raise InvalidState("effect %s/%s not found" % (job_id, effect_key))
            state, owner, effect_fence = rows[0]
            if state == CONFIRMED and owner == worker and int(effect_fence) == int(fence):
                return True
            raise StaleFence(
                "effect %s/%s is %s owned by %r fence %s"
                % (job_id, effect_key, state, owner, effect_fence)
            )

    def reopen_unknown_effect(self, job_id, effect_key, expected_fence,
                              new_fence, worker):
        """Turn an UNKNOWN effect into a fresh intent for a new generation.

        Unlike resolve_unknown_effect(observed=False), this keeps an explicit
        event that the previous outcome was unknown; it does not claim the
        operation never happened.  Callers must only use it for work that is
        safe to rebuild.
        """
        with self._tx() as con:
            self._require_owner(con, job_id, worker, new_fence)
            rows = con.run(
                """UPDATE ledger_effects
                      SET state='PENDING', fence_token=:nf, owner=:w,
                          updated_at=now()
                    WHERE job_id=:j AND effect_key=:k AND state='UNKNOWN'
                      AND fence_token=:ef AND fence_token < :nf
                RETURNING state""",
                j=job_id, k=effect_key, nf=new_fence, w=worker,
                ef=expected_fence,
            )
            if not rows:
                raise StaleObservation(
                    "effect %s/%s is not reopenable from generation %s"
                    % (job_id, effect_key, expected_fence))
            self._event(con, job_id, "effect_reopened",
                        {"key": effect_key, "previous": "UNKNOWN",
                         "from_generation": expected_fence,
                         "to_generation": new_fence})
            return True

    def complete_recovery(self, job_id, observation_id, worker, result=None):
        """Close a RECOVERING job as SUCCEEDED from a terminal product turn.

        Used when the runtime is already gone/completed but the guest wrote a
        successful turn before the worker died; re-running would duplicate it.
        """
        if not worker:
            raise InvalidState("complete recovery requires a worker id")
        with self._tx() as con:
            obs = con.run(
                """SELECT job_id,recovery_epoch,runtime_ref,alive
                     FROM ledger_observations WHERE id=:o FOR UPDATE""",
                o=observation_id)
            if not obs:
                raise InvalidState("observation %s not found" % observation_id)
            obs_job, obs_epoch, obs_ref, alive = obs[0]
            if obs_job != job_id:
                raise StaleObservation("observation belongs to another job")
            rows = con.run(
                """SELECT state,recovery_epoch,runtime_ref
                     FROM ledger_jobs WHERE id=:j FOR UPDATE""", j=job_id)
            if not rows:
                raise InvalidState("job %s not found" % job_id)
            state, epoch, ref = rows[0]
            if state != RECOVERING or int(epoch) != int(obs_epoch):
                raise StaleObservation("job %s is not RECOVERING at epoch %s"
                                       % (job_id, obs_epoch))
            if obs_ref is not None and ref is not None and obs_ref != ref:
                raise StaleObservation("observation runtime does not match")
            con.run(
                """UPDATE ledger_jobs
                      SET state='SUCCEEDED', owner=NULL, lease_until=NULL,
                          result=(:r)::jsonb, runtime_state='terminated',
                          release_state=CASE WHEN runtime_ref IS NOT NULL
                                             THEN 'PENDING' ELSE 'NONE' END,
                          recovery_resolution='complete',
                          fence_token=fence_token+1, updated_at=now()
                    WHERE id=:j""",
                r=json.dumps(result or {}), j=job_id)
            self._event(con, job_id, "recovery_completed",
                        {"worker": worker, "observation": observation_id,
                         "runtime_ref": ref})
            return {"state": SUCCEEDED}

    def effect_state(self, job_id, effect_key):
        with self._tx() as con:
            rows = con.run(
                """SELECT state,response,fence_token,owner FROM ledger_effects
                    WHERE job_id=:j AND effect_key=:k""",
                j=job_id, k=effect_key,
            )
            if not rows:
                return None
            return {"state": rows[0][0], "response": rows[0][1],
                    "fence_token": rows[0][2], "owner": rows[0][3]}

    def resolve_unknown_effect(self, job_id, effect_key, expected_fence,
                               observed, response=None):
        """Reconciler outcome for an UNKNOWN effect, bound to its generation.

        observed=True  -> CONFIRMED (the call happened).
        observed=False -> NOT_APPLIED (safe to register a new intent later).
        """
        with self._tx() as con:
            if observed:
                rows = con.run(
                    """UPDATE ledger_effects
                          SET state='CONFIRMED', response=(:r)::jsonb, updated_at=now()
                        WHERE job_id=:j AND effect_key=:k AND state='UNKNOWN'
                          AND fence_token=:f
                    RETURNING state""",
                    j=job_id, k=effect_key, f=expected_fence,
                    r=json.dumps(response or {}),
                )
            else:
                rows = con.run(
                    """UPDATE ledger_effects
                          SET state='NOT_APPLIED', updated_at=now()
                        WHERE job_id=:j AND effect_key=:k AND state='UNKNOWN'
                          AND fence_token=:f
                    RETURNING state""",
                    j=job_id, k=effect_key, f=expected_fence,
                )
            if not rows:
                current = con.run(
                    "SELECT state,fence_token FROM ledger_effects "
                    "WHERE job_id=:j AND effect_key=:k", j=job_id, k=effect_key,
                )
                if not current:
                    raise InvalidState("effect %s/%s not found" % (job_id, effect_key))
                state, effect_fence = current[0]
                if int(effect_fence) != int(expected_fence):
                    raise StaleObservation(
                        "effect %s/%s belongs to generation %s, not %s"
                        % (job_id, effect_key, effect_fence, expected_fence)
                    )
                raise InvalidState("effect %s/%s is %s, not UNKNOWN"
                                   % (job_id, effect_key, state))
            self._event(con, job_id, "effect_resolved",
                        {"key": effect_key, "observed": observed,
                         "generation": expected_fence})
            return rows[0][0]

    # -------------------------------------------------------------------- read
    def get(self, job_id, *, across_tenants=False):
        with self._tx(privileged=across_tenants) as con:
            rows = con.run(
                """SELECT id,tenant,kind,state,owner,fence_token,recovery_epoch,
                          attempts,runtime_kind,runtime_ref,runtime_state,
                          release_state,release_error,recovery_resolution,
                          last_error,payload,result
                     FROM ledger_jobs WHERE id=:j""", j=job_id,
            )
            if not rows:
                return None
            r = rows[0]
            keys = ["id", "tenant", "kind", "state", "owner", "fence_token",
                    "recovery_epoch", "attempts", "runtime_kind", "runtime_ref",
                    "runtime_state", "release_state", "release_error",
                    "recovery_resolution", "last_error", "payload", "result"]
            return dict(zip(keys, r))

    def get_privileged(self, job_id):
        """Platform-side job lookup across tenants (pool/rekey channels only)."""
        with self._tx(privileged=True) as con:
            rows = con.run(
                """SELECT id,tenant,tenant_id,kind,state,owner,fence_token,
                          recovery_epoch,attempts,runtime_kind,runtime_ref,
                          runtime_state,release_state,release_error,
                          recovery_resolution,last_error,payload,result
                     FROM ledger_jobs WHERE id=:j""", j=job_id,
            )
            if not rows:
                return None
            keys = ["id", "tenant", "tenant_id", "kind", "state", "owner",
                    "fence_token", "recovery_epoch", "attempts", "runtime_kind",
                    "runtime_ref", "runtime_state", "release_state",
                    "release_error", "recovery_resolution", "last_error",
                    "payload", "result"]
            return dict(zip(keys, rows[0]))

    def runtime_pool_claim(self, job_id, runtime_ref):
        """True when a Cube pool guest was transferred to this job in the ledger."""
        with self._tx(privileged=True) as con:
            rows = con.run(
                """SELECT e.state,e.runtime_ref,e.job_id,j.state,j.release_state,
                          j.kind,j.runtime_kind
                     FROM runtime_pool_entries e
                     JOIN ledger_jobs j ON j.id=e.job_id
                    WHERE e.claimed_job_id=:job AND e.runtime_ref=:ref
                      AND e.state='CLAIMED'""", job=job_id, ref=runtime_ref)
            if not rows:
                return False
            state, ref, parent, pstate, prelease, pkind, pruntime = rows[0]
            task = con.run(
                """SELECT runtime_kind,runtime_ref,state FROM ledger_jobs
                    WHERE id=:j""", j=job_id)
            if not task:
                return False
            return bool(
                state == "CLAIMED" and ref == runtime_ref
                and pstate == "SUCCEEDED" and prelease == "TRANSFERRED"
                and pkind == "warm_pool" and pruntime == "cube"
                and tuple(task[0][:2]) == ("cube", runtime_ref)
                and task[0][2] in ("CLAIMED", "RUNNING", "RECOVERING"))

    def list_jobs(self, tenant=None, limit=100):
        with self._tx() as con:
            if tenant is None:
                rows = con.run(
                    """SELECT id,tenant,kind,state,runtime_kind,runtime_ref,
                              runtime_state,release_state,attempts,payload,
                              last_error,created_at
                         FROM ledger_jobs ORDER BY created_at DESC LIMIT :n""", n=limit)
            else:
                rows = con.run(
                    """SELECT id,tenant,kind,state,runtime_kind,runtime_ref,
                              runtime_state,release_state,attempts,payload,
                              last_error,created_at
                         FROM ledger_jobs WHERE tenant=:t
                        ORDER BY created_at DESC LIMIT :n""", t=tenant, n=limit)
            keys = ["id", "tenant", "kind", "state", "runtime_kind", "runtime_ref",
                    "runtime_state", "release_state", "attempts", "payload",
                    "last_error", "created_at"]
            return [dict(zip(keys, r)) for r in rows]

    def maintenance_tenants(self):
        """Return tenants whose active jobs or releases require maintenance."""
        with self._tx(privileged=True) as con:
            return [row[0] for row in con.run(
                """SELECT DISTINCT tenant_id FROM ledger_jobs
                    WHERE state IN ('CLAIMED','RUNNING','RECOVERING')
                       OR release_state IN ('PENDING','FAILED')
                       OR (state='QUEUED' AND not_before='infinity')""")]

    def list_recovering(self):
        with self._tx() as con:
            rows = con.run(
                """SELECT id,tenant,kind,runtime_kind,runtime_ref,recovery_epoch,
                          attempts,payload,updated_at,tenant_id
                     FROM ledger_jobs WHERE state='RECOVERING' ORDER BY updated_at"""
            )
            keys = ["id", "tenant", "kind", "runtime_kind", "runtime_ref",
                    "recovery_epoch", "attempts", "payload", "updated_at", "tenant_id"]
            return [dict(zip(keys, r)) for r in rows]

    def cancel_job(self, job_id, tenant=None, *, connection=None):
        """Cancel a queued/claimed/running/recovering job.

        A running worker's next write fails the state check and it stops; the
        reconciler owns the runtime release. Returns True when cancelled.
        """
        with (contextlib.nullcontext(connection) if connection is not None else self._tx()) as con:
            if tenant is None:
                rows = con.run(
                    """UPDATE ledger_jobs
                          SET state='CANCELLED', owner=NULL, lease_until=NULL,
                              release_state=CASE WHEN runtime_ref IS NOT NULL
                                                 THEN 'PENDING' ELSE release_state END,
                              updated_at=now()
                        WHERE id=:j AND state IN ('QUEUED','CLAIMED','RUNNING','RECOVERING')
                    RETURNING id""", j=job_id)
            else:
                rows = con.run(
                    """UPDATE ledger_jobs
                          SET state='CANCELLED', owner=NULL, lease_until=NULL,
                              release_state=CASE WHEN runtime_ref IS NOT NULL
                                                 THEN 'PENDING' ELSE release_state END,
                              updated_at=now()
                        WHERE id=:j AND tenant=:t
                          AND state IN ('QUEUED','CLAIMED','RUNNING','RECOVERING')
                    RETURNING id""", j=job_id, t=tenant)
            if rows:
                self._event(con, job_id, "cancelled", {})
                return True
            return False
