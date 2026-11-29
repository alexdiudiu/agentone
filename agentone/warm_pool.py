"""Single-use Cube guests with ledger-backed ownership transfer."""
import hashlib
import json
import logging
import time
import uuid

from provider.task_ledger import LedgerError
from . import config

log = logging.getLogger("agentone.warm_pool")
POOL_TENANT = "platform:warm-pool"


def pool_key():
    profile = {
        "version": 1, "kind": "cube", "template": config.CUBE_TEMPLATE_ID,
        "task_timeout": config.TASK_TIMEOUT_SECONDS, "ready_ttl": config.CUBE_WARM_POOL_TTL,
        "template_fingerprint": config.CUBE_POOL_TEMPLATE_FINGERPRINT,
        "api": config.CUBE_API_URL, "egress": sorted(config.CUBE_EGRESS_ALLOW),
        "sandbox_domain": config.CUBE_SANDBOX_DOMAIN,
        "proxy_ip": config.CUBE_PROXY_NODE_IP, "proxy_port": config.CUBE_PROXY_PORT,
    }
    return hashlib.sha256(json.dumps(profile, sort_keys=True).encode()).hexdigest()



def enabled():
    return config.CUBE_WARM_POOL_TARGET > 0 and bool(config.CUBE_POOL_TEMPLATE_FINGERPRINT)


def claim(ledger, job_id, worker, fence):
    """Return None only when no safe slot was transferred."""
    if not enabled():
        return None
    key = pool_key()
    with ledger._tx() as con:
        ledger._require_owner(con, job_id, worker, fence)
        current = con.run("SELECT runtime_ref FROM ledger_jobs WHERE id=:j", j=job_id)
        if current[0][0]:
            raise LedgerError("runtime is already assigned")
        rows = con.run(
            """SELECT id,job_id,holder_worker,holder_fence,runtime_ref
                 FROM runtime_pool_entries
                WHERE pool_key=:k AND state='READY' AND expires_at>now()
                ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1""", k=key)
        if not rows:
            return None
        entry, parent, holder, parent_fence, ref = rows[0]
        try:
            ledger._require_owner(con, parent, holder, parent_fence)
        except LedgerError:
            con.run("UPDATE runtime_pool_entries SET state='RETIRING',updated_at=now() WHERE id=:i", i=entry)
            return None
        runtime = con.run(
            "SELECT runtime_kind,runtime_ref,kind,tenant FROM ledger_jobs WHERE id=:j", j=parent)[0]
        if tuple(runtime) != ("cube", ref, "warm_pool", POOL_TENANT) or not ref:
            raise LedgerError("pool runtime ownership mismatch")
        ledger._guarded_update(
            con, parent, holder, parent_fence,
            "state='SUCCEEDED',lease_until=NULL,release_state='TRANSFERRED',runtime_state='transferred'")
        ledger.record_runtime(job_id, "cube", ref, worker, fence, connection=con)
        con.run(
            """UPDATE runtime_pool_entries SET state='CLAIMED',claimed_job_id=:j,
                   updated_at=now() WHERE id=:i""", j=job_id, i=entry)
        ledger._event(con, parent, "runtime_transferred", {"to_job": job_id, "ref": ref})
        ledger._event(con, job_id, "runtime_received", {"from_job": parent, "ref": ref})
        return ref


class CubePoolManager:
    def __init__(self, ledger, adapter_factory):
        self.ledger = ledger
        self.adapter_factory = adapter_factory
        self.worker = "cube-pool-" + uuid.uuid4().hex[:12]

    def _reserve(self):
        if not enabled():
            return None
        key = pool_key()
        with self.ledger._tx() as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-cube-pool-capacity'))")
            count = con.run(
                """SELECT count(*) FROM runtime_pool_entries
                    WHERE state IN ('CREATING','READY','RETIRING')""")[0][0]
            if count >= config.CUBE_WARM_POOL_TARGET:
                return None
            payload = {"kind": "warm_pool", "runtime_kind": "cube", "pool_key": key}
            job_id = self.ledger.enqueue("warm_pool", payload, tenant=POOL_TENANT, connection=con)
            job = self.ledger.claim(
                self.worker, config.LEASE_SECONDS, job_id=job_id, connection=con)
            self.ledger.start(job_id, self.worker, job["fence_token"], connection=con)
            entry = str(uuid.uuid4())
            con.run(
                """INSERT INTO runtime_pool_entries(
                       id,pool_key,job_id,holder_worker,holder_fence,expires_at)
                   VALUES(:i,:k,:j,:w,:f,now()+make_interval(secs => :ttl))""",
                i=entry, k=key, j=job_id, w=self.worker, f=job["fence_token"],
                ttl=config.CUBE_WARM_POOL_TTL)
            return entry, job_id, job["fence_token"], key

    def _retire(self, entry, job_id, fence):
        with self.ledger._tx() as con:
            changed = con.run(
                """UPDATE runtime_pool_entries SET state='RETIRING',updated_at=now()
                    WHERE id=:i AND state IN ('CREATING','READY') RETURNING id""", i=entry)
            if not changed:
                return
        job = self.ledger.get(job_id) or {}
        if not job.get("runtime_ref") and self.ledger.effect_state(job_id, "run"):
            # A timed-out create may still have produced a guest. Let lease
            # recovery observe it instead of closing its release obligation.
            return
        try:
            self.ledger.fail(job_id, self.worker, fence, "unused pool guest retired")
        except LedgerError:
            # An expired lease is resolved by the existing reconciler.
            pass

    def _populate(self, reserved):
        entry, job_id, fence, key = reserved
        adapter = self.adapter_factory("cube", {})
        try:
            if adapter.template_fingerprint() != config.CUBE_POOL_TEMPLATE_FINGERPRINT:
                raise RuntimeError("pool template generation changed")
            decision = self.ledger.begin_effect(job_id, "run", key, self.worker, fence)["decision"]
            if decision != "CALL":
                raise LedgerError("pool create outcome needs observation")
            ref = adapter.create_pool(job_id, POOL_TENANT,
                                 {"fence": fence, "template": config.CUBE_TEMPLATE_ID})
            self.ledger.record_runtime(job_id, "cube", ref, self.worker, fence)
            if not self.ledger.check_lease(job_id, self.worker, fence):
                raise LedgerError("pool create lease lost")
            result = adapter.run(ref, "python3 -c 'print(1)'", timeout=20)
            if result.get("exit_code") != 0:
                raise RuntimeError("pool readiness command failed")
            if adapter.template_fingerprint() != config.CUBE_POOL_TEMPLATE_FINGERPRINT:
                raise RuntimeError("pool template generation changed during preparation")
            self.ledger.confirm_effect(job_id, "run", self.worker, fence, {"ready": True})
            with self.ledger._tx() as con:
                rows = con.run(
                    """SELECT state FROM runtime_pool_entries WHERE id=:i FOR UPDATE""", i=entry)
                if not rows or rows[0][0] != "CREATING":
                    return
                self.ledger._require_owner(con, job_id, self.worker, fence)
                con.run(
                    """UPDATE runtime_pool_entries SET state='READY',runtime_ref=:r,
                           updated_at=now() WHERE id=:i AND expires_at>now()""", r=ref, i=entry)
        except Exception:
            log.exception("pool guest preparation failed")
            self._retire(entry, job_id, fence)

    def _sync(self):
        with self.ledger._tx() as con:
            entries = con.run(
                """SELECT id,job_id,holder_worker,holder_fence,state,
                          expires_at>now(),pool_key FROM runtime_pool_entries
                    WHERE state IN ('CREATING','READY','RETIRING')""")
        for entry, job_id, holder, fence, state, fresh, key in entries:
            job = self.ledger.get(job_id)
            if not job:
                log.error("pool entry has no ledger owner")
                continue
            never_created = (job["state"] in ("SUCCEEDED", "FAILED", "CANCELLED")
                             and job["release_state"] == "NONE" and not job.get("runtime_ref")
                             and not self.ledger.effect_state(job_id, "run"))
            if job["release_state"] == "RELEASED" or never_created:
                with self.ledger._tx() as con:
                    con.run(
                        """UPDATE runtime_pool_entries SET state='RETIRED',updated_at=now()
                            WHERE id=:i AND state IN ('CREATING','READY','RETIRING')""", i=entry)
                continue
            if holder != self.worker:
                continue
            if state == "RETIRING" or not fresh or key != pool_key() or not enabled():
                self._retire(entry, job_id, fence)
                continue
            try:
                self.ledger.heartbeat(job_id, self.worker, fence)
            except LedgerError:
                self._retire(entry, job_id, fence)

    def loop(self):
        while True:
            try:
                self._sync()
                reserved = self._reserve() if enabled() else None
                if reserved:
                    self._populate(reserved)
            except Exception:
                log.exception("pool maintenance pass failed")
            time.sleep(1 if config.CUBE_WARM_POOL_TARGET else 10)
