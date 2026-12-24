"""Single-use Cube guests with ledger-backed ownership transfer.

v72.2 adds an opt-in autoscaling mode driven by ``cube_pool_targets``.  A
pool identity is derived from profile + template + template fingerprint +
network fingerprint, so Sandboxes created for one Cube pool can never be
claimed for a different pool.  Static manual mode (CUBE_WARM_POOL_TARGET) is
kept intact and does not require a target row.
"""
import hashlib
import json
import logging
import re
import time
import uuid

from provider.task_ledger import LedgerError
from . import config, tenant_scheduler

log = logging.getLogger("agentone.warm_pool")
POOL_TENANT = "platform:warm-pool"
PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS cube_pool_targets (
  pool_key TEXT PRIMARY KEY,
  pool_name TEXT NOT NULL DEFAULT '',
  profile TEXT NOT NULL DEFAULT 'default',
  template TEXT NOT NULL DEFAULT '',
  template_fingerprint TEXT NOT NULL DEFAULT '',
  network_fingerprint TEXT NOT NULL DEFAULT '',
  desired INT NOT NULL DEFAULT 0,
  ready INT NOT NULL DEFAULT 0,
  pending INT NOT NULL DEFAULT 0,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cube_pool_targets_profile
  ON cube_pool_targets(profile);
ALTER TABLE runtime_pool_entries ADD COLUMN IF NOT EXISTS profile TEXT NOT NULL DEFAULT 'default';
"""


def init_schema(ledger):
    with ledger._tx(privileged=True) as con:
        con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-cube-pool-schema'))")
        for statement in SCHEMA.strip().split(";\n"):
            if statement.strip():
                con.run(statement)


def _network(spec):
    raw = spec.get("network") if isinstance(spec, dict) else None
    if isinstance(raw, dict) and raw:
        allow_internet = raw.get("allow_internet_access", True)
        allow_out = raw.get("allow_out")
        if allow_out is None:
            allow_out = raw.get("egress_allow")
        deny_out = raw.get("deny_out")
        if allow_out is None:
            allow_out = config.CUBE_EGRESS_ALLOW
        if deny_out is None:
            deny_out = ["0.0.0.0/0"]
    else:
        allow_internet = True
        allow_out = (spec.get("egress_allow")
                     if isinstance(spec, dict) else None)
        if allow_out is None:
            allow_out = config.CUBE_EGRESS_ALLOW
        deny_out = ["0.0.0.0/0"]
    return {
        "allow_internet_access": bool(allow_internet),
        "allow_out": sorted(str(item) for item in allow_out),
        "deny_out": [str(item) for item in deny_out],
    }


def _network_fingerprint(network):
    profile = dict(network)
    profile.update({
        "api": config.CUBE_API_URL,
        "sandbox_domain": config.CUBE_SANDBOX_DOMAIN,
        "proxy_ip": config.CUBE_PROXY_NODE_IP,
        "proxy_port": int(config.CUBE_PROXY_PORT),
    })
    return hashlib.sha256(
        json.dumps(profile, sort_keys=True).encode()).hexdigest()


def _make_spec(name, profile, template, fingerprint, network,
               min_replicas=0, max_replicas=1, scale_down_delay=0,
               ready_ttl=None, weight=1):
    network = {
        "allow_internet_access": bool(network["allow_internet_access"]),
        "allow_out": list(network["allow_out"]),
        "deny_out": list(network["deny_out"]),
    }
    net_fp = _network_fingerprint(network)
    ttl = int(ready_ttl or config.CUBE_WARM_POOL_TTL)
    identity = {
        "version": 2,
        "kind": "cube",
        "profile": str(profile),
        "template": str(template),
        "template_fingerprint": str(fingerprint),
        "network_fingerprint": net_fp,
        "ready_ttl": ttl,
        "task_timeout": config.TASK_TIMEOUT_SECONDS,
    }
    key = hashlib.sha256(
        json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return {
        "key": key,
        "name": str(name),
        "profile": str(profile),
        "template": str(template),
        "template_fingerprint": str(fingerprint),
        "network": network,
        "network_fingerprint": net_fp,
        "min_replicas": max(0, int(min_replicas)),
        "max_replicas": max(0, int(max_replicas)),
        "scale_down_delay_seconds": max(0, int(scale_down_delay)),
        "ready_ttl": ttl,
        "weight": max(1, int(weight)),
    }


def _default_spec():
    return _make_spec(
        "cube-default", "default", config.CUBE_TEMPLATE_ID,
        config.CUBE_POOL_TEMPLATE_FINGERPRINT,
        _network({}),
        min_replicas=0,
        max_replicas=max(1, int(config.CUBE_WARM_POOL_TARGET)),
        scale_down_delay=0,
    )


def _parse_specs():
    raw = getattr(config, "CUBE_POOL_SPECS", "")
    if isinstance(raw, str):
        if not raw.strip():
            return []
        try:
            data = json.loads(raw)
        except ValueError:
            log.error("AGENTONE_CUBE_POOL_SPECS is not valid JSON")
            return []
    else:
        data = raw
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        log.error("AGENTONE_CUBE_POOL_SPECS must be a JSON list")
        return []
    specs = []
    seen = set()
    for item in data:
        if not isinstance(item, dict):
            continue
        profile = str(item.get("profile") or "default")
        if not PROFILE_RE.match(profile):
            log.error("ignoring cube pool spec with invalid profile %r", profile)
            continue
        template = str(item.get("template") or config.CUBE_TEMPLATE_ID)
        fingerprint = str(
            item.get("template_fingerprint")
            or config.CUBE_POOL_TEMPLATE_FINGERPRINT)
        if not template or not fingerprint:
            log.error("ignoring cube pool spec %r without template fingerprint",
                      item.get("name") or profile)
            continue
        if (profile, template) in seen:
            log.error("ignoring duplicate cube pool spec for %s/%s",
                      profile, template)
            continue
        seen.add((profile, template))
        try:
            min_r = int(item.get("min_replicas", config.CUBE_POOL_MIN))
            max_r = int(item.get("max_replicas", config.CUBE_POOL_MAX))
            delay = int(item.get(
                "scale_down_delay_seconds",
                config.CUBE_POOL_SCALE_DOWN_DELAY_SECONDS))
            ttl = int(item.get("ready_ttl", config.CUBE_WARM_POOL_TTL))
            weight = int(item.get("weight", 1))
        except (TypeError, ValueError):
            log.error("ignoring cube pool spec %r with non-integer limits",
                      item.get("name") or profile)
            continue
        max_r = max(0, min(8, max_r))
        min_r = max(0, min(max_r, min_r))
        ttl = max(30, min(180, ttl))
        name = str(item.get("name") or ("cube-" + profile))
        specs.append(_make_spec(
            name, profile, template, fingerprint, _network(item),
            min_replicas=min_r, max_replicas=max_r,
            scale_down_delay=max(0, delay), ready_ttl=ttl, weight=weight))
    return specs


def pool_specs():
    """Configured Cube pool specs (static default or autoscale list)."""
    if getattr(config, "CUBE_POOL_AUTOSCALE", False):
        return _parse_specs()
    return [_default_spec()]


def autoscale_enabled():
    return (bool(getattr(config, "CUBE_POOL_AUTOSCALE", False))
            and bool(pool_specs()))


def pool_key(spec=None):
    """Stable pool identity; auto pools never share a key with another spec."""
    return (spec or _default_spec())["key"]


def enabled():
    if getattr(config, "CUBE_POOL_AUTOSCALE", False):
        return autoscale_enabled()
    return (config.CUBE_WARM_POOL_TARGET > 0
            and bool(config.CUBE_POOL_TEMPLATE_FINGERPRINT))


def template_fingerprint(adapter, spec):
    """Adapter template fingerprint for one pool spec (optional arg fallback)."""
    fn = getattr(adapter, "template_fingerprint", None)
    if not callable(fn):
        raise RuntimeError("runtime does not expose template fingerprint")
    try:
        return fn(spec["template"])
    except TypeError:
        return fn()


def spec_for_job(payload):
    """Select the configured pool spec whose template/profile the job names."""
    if not enabled():
        return None
    specs = pool_specs()
    if not specs:
        return None
    profile = payload.get("pool_profile") or "default"
    template = payload.get("template") or config.CUBE_TEMPLATE_ID
    if not getattr(config, "CUBE_POOL_AUTOSCALE", False):
        spec = specs[0]
        if profile != spec["profile"] or template != spec["template"]:
            return None
        return spec
    matches = [spec for spec in specs
               if spec["profile"] == profile and spec["template"] == template]
    return matches[0] if len(matches) == 1 else None


def _pending_by_pool(ledger):
    with ledger._tx(privileged=True) as con:
        rows = con.run(
            """SELECT COALESCE(payload->>'pool_profile','default'),
                      COALESCE(payload->>'template',:default_template),count(*)
                 FROM ledger_jobs
                WHERE state='QUEUED' AND kind='agent_turn'
                  AND COALESCE(payload->>'runtime_kind','container')='cube'
                GROUP BY 1,2 ORDER BY 1,2""",
            default_template=config.CUBE_TEMPLATE_ID)
    return {(row[0], row[1]): int(row[2]) for row in rows}


def _set_target(ledger, spec, desired, ready, pending):
    with ledger._tx(privileged=True) as con:
        con.run(
            """INSERT INTO cube_pool_targets(
                   pool_key,pool_name,profile,template,template_fingerprint,
                   network_fingerprint,desired,ready,pending,updated_at)
               VALUES(:k,:name,:p,:t,:f,:n,:d,:r,:q,now())
               ON CONFLICT (pool_key) DO UPDATE SET
                 pool_name=EXCLUDED.pool_name, profile=EXCLUDED.profile,
                 template=EXCLUDED.template,
                 template_fingerprint=EXCLUDED.template_fingerprint,
                 network_fingerprint=EXCLUDED.network_fingerprint,
                 desired=EXCLUDED.desired, ready=EXCLUDED.ready,
                 pending=EXCLUDED.pending, updated_at=now()""",
            k=spec["key"], name=spec["name"], p=spec["profile"],
            t=spec["template"], f=spec["template_fingerprint"],
            n=spec["network_fingerprint"], d=int(desired), r=int(ready),
            q=int(pending))


def cube_target(ledger, key):
    with ledger._tx(privileged=True) as con:
        rows = con.run(
            """SELECT pool_key,pool_name,profile,template,
                      template_fingerprint,network_fingerprint,desired,ready,
                      pending,updated_at,
                      GREATEST(EXTRACT(EPOCH FROM (now()-updated_at)),0)
                 FROM cube_pool_targets WHERE pool_key=:k""", k=key)
    if not rows:
        return None
    r = rows[0]
    keys = ["pool_key", "pool_name", "profile", "template",
            "template_fingerprint", "network_fingerprint", "desired", "ready",
            "pending", "updated_at", "age_seconds"]
    value = dict(zip(keys, r))
    value["desired"] = int(value["desired"])
    value["ready"] = int(value["ready"])
    value["pending"] = int(value["pending"])
    value["age_seconds"] = float(value["age_seconds"] or 0)
    return value


def sizer_pass(ledger, specs=None):
    """Queue-driven per-Cube-pool targets, reusing v72.1 desired weighting.

    Only QUEUED agent_turn jobs targeting a Cube runtime are counted, split by
    (pool_profile, template) across tenants with privileged access.  Container
    pool targets remain in their own table and are never touched here.
    """
    if not autoscale_enabled():
        return {}
    specs = specs if specs is not None else pool_specs()
    if not specs:
        return {}
    counts = _pending_by_pool(ledger)
    pending_by_key = {
        spec["key"]: int(counts.get((spec["profile"], spec["template"]), 0))
        for spec in specs
    }
    from .container_pool import ContainerPool
    from .worker import _weighted_desired
    pool = ContainerPool(ledger)
    budget = pool.desired(
        int(sum(pending_by_key.values())),
        cap=max(1, int(getattr(config, "CUBE_POOL_MAX", 4))))
    weights = {spec["key"]: spec["weight"] for spec in specs}
    desired_by_key = _weighted_desired(
        budget, list(pending_by_key), pending_by_key, weights)
    with ledger._tx(privileged=True) as con:
        ready_rows = con.run(
            """SELECT pool_key,count(*) FROM runtime_pool_entries
                WHERE state='READY' AND expires_at>now() GROUP BY 1""")
    ready_counts = {row[0]: int(row[1]) for row in ready_rows}
    applied = {}
    for spec in specs:
        key = spec["key"]
        pending = pending_by_key[key]
        desired = int(desired_by_key.get(key, 0))
        _set_target(ledger, spec, desired, ready_counts.get(key, 0), pending)
        applied[key] = {
            "pool_key": key, "pool_name": spec["name"],
            "profile": spec["profile"], "desired": desired,
            "pending": pending, "ready": ready_counts.get(key, 0),
        }
    return applied


def claim(ledger, job_id, worker, fence, spec=None):
    """Return None only when no safe slot was transferred."""
    if not enabled():
        return None
    if spec is None:
        specs = pool_specs()
        if not specs:
            return None
        spec = next(
            (item for item in specs
             if item["profile"] == "default"
             and item["template"] == config.CUBE_TEMPLATE_ID),
            specs[0])
    key = spec["key"]
    # Pool entries are platform-owned; a tenant task must still not see or
    # touch another tenant's entries, so the platform operation is privileged
    # while the task lease/fence is checked explicitly.
    with ledger._tx(privileged=True) as con:
        ledger._require_owner(con, job_id, worker, fence)
        current = con.run("SELECT runtime_ref FROM ledger_jobs WHERE id=:j", j=job_id)
        if current[0][0]:
            raise LedgerError("runtime is already assigned")
        if not tenant_scheduler.allows_job_con(con, job_id):
            return None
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
        parent_payload = con.run(
            "SELECT payload FROM ledger_jobs WHERE id=:j", j=parent)[0][0]
        if isinstance(parent_payload, (bytes, bytearray)):
            parent_payload = parent_payload.decode()
        if isinstance(parent_payload, str):
            try:
                parent_payload = json.loads(parent_payload)
            except ValueError:
                parent_payload = {}
        if not isinstance(parent_payload, dict):
            parent_payload = {}
        if parent_payload.get("pool_key") not in (None, key):
            raise LedgerError("pool runtime identity mismatch")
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
        self._down_since = {}
        self._stale_logged = {}

    def _reserve(self, spec=None, limit=None):
        auto = autoscale_enabled()
        if not enabled():
            return None
        if spec is None:
            specs = pool_specs()
            if not specs:
                return None
            spec = specs[0]
        key = spec["key"]
        with self.ledger._tx(privileged=True) as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext('agentone-cube-pool-capacity'))")
            if auto:
                count = con.run(
                    """SELECT count(*) FROM runtime_pool_entries
                        WHERE pool_key=:k
                          AND state IN ('CREATING','READY','CLAIMED','RETIRING')""",
                    k=key)[0][0]
                cap_limit = int(limit) if limit is not None else int(
                    spec.get("max_replicas", config.CUBE_POOL_MAX))
                if count >= cap_limit:
                    return None
            else:
                count = con.run(
                    """SELECT count(*) FROM runtime_pool_entries
                        WHERE pool_key=:k
                          AND state IN ('CREATING','READY','RETIRING')""",
                    k=key)[0][0]
                if count >= config.CUBE_WARM_POOL_TARGET:
                    return None
            payload = {
                "kind": "warm_pool", "runtime_kind": "cube", "pool_key": key,
                "pool_profile": spec["profile"], "pool_name": spec["name"],
                "template": spec["template"],
                "network_fingerprint": spec["network_fingerprint"],
            }
            job_id = self.ledger.enqueue("warm_pool", payload, tenant=POOL_TENANT, connection=con)
            job = self.ledger.claim(
                self.worker, config.LEASE_SECONDS, job_id=job_id, connection=con)
            self.ledger.start(job_id, self.worker, job["fence_token"], connection=con)
            entry = str(uuid.uuid4())
            con.run(
                """INSERT INTO runtime_pool_entries(
                       id,pool_key,profile,job_id,holder_worker,holder_fence,expires_at)
                   VALUES(:i,:k,:p,:j,:w,:f,now()+make_interval(secs => :ttl))""",
                i=entry, k=key, p=spec["profile"], j=job_id, w=self.worker,
                f=job["fence_token"], ttl=spec.get("ready_ttl", config.CUBE_WARM_POOL_TTL))
            return entry, job_id, job["fence_token"], key

    def _retire(self, entry, job_id, fence):
        with self.ledger._tx() as con:
            changed = con.run(
                """UPDATE runtime_pool_entries SET state='RETIRING',updated_at=now()
                    WHERE id=:i AND state IN ('CREATING','READY') RETURNING id""", i=entry)
            if not changed:
                return False
        job = self._get_job(job_id) or {}
        if not job.get("runtime_ref") and self.ledger.effect_state(job_id, "run"):
            # A timed-out create may still have produced a guest. Let lease
            # recovery observe it instead of closing its release obligation.
            return True
        try:
            self.ledger.fail(job_id, self.worker, fence, "unused pool guest retired")
        except LedgerError:
            # An expired lease is resolved by the existing reconciler.
            pass
        return True

    def _fingerprint(self, adapter, spec):
        return template_fingerprint(adapter, spec)

    def _find_sandboxes(self, adapter, job_id):
        finder = getattr(adapter, "find_all_by_job", None)
        if callable(finder):
            try:
                refs = finder(job_id) or []
                return [ref for ref in refs if ref]
            except Exception:
                log.exception("cube pool sandbox discovery failed for %s", job_id)
                raise
        lister = getattr(adapter, "list_managed", None)
        if callable(lister):
            try:
                return [item[1] for item in (lister() or [])
                        if len(item) > 1 and item[0] == job_id and item[1]]
            except Exception:
                log.exception("cube pool managed list failed for %s", job_id)
                raise
        one = getattr(adapter, "find_by_job", None)
        if callable(one):
            ref = one(job_id)
            return [ref] if ref else []
        return []

    def _handle_uncertain_create(self, entry, job_id, fence, spec, adapter):
        """Discover what a failed SDK call actually created; never blind retry."""
        refs = self._find_sandboxes(adapter, job_id)
        if len(refs) > 1:
            keep = refs[0]
            for extra in refs[1:]:
                result = adapter.delete(extra)
                if result is False:
                    raise RuntimeError("duplicate pool sandbox deletion unconfirmed")
            refs = [keep]
        if not refs:
            return
        ref = refs[0]
        job = self._get_job(job_id) or {}
        if job.get("state") in ("CLAIMED", "RUNNING") and not job.get("runtime_ref"):
            try:
                self.ledger.record_runtime(job_id, "cube", ref, self.worker, fence)
            except LedgerError:
                log.warning("pool create discovered %s but lease changed", ref)

    def _populate(self, reserved, spec=None):
        entry, job_id, fence, key = reserved
        if spec is None:
            spec = next((item for item in pool_specs()
                         if item["key"] == key), None)
            if spec is None and key == _default_spec()["key"]:
                spec = _default_spec()
        if spec is None:
            self._retire(entry, job_id, fence)
            return False
        auto = autoscale_enabled()
        adapter = self.adapter_factory("cube", {})
        try:
            if self._fingerprint(adapter, spec) != spec["template_fingerprint"]:
                raise RuntimeError("pool template generation changed")
            decision = self.ledger.begin_effect(job_id, "run", key, self.worker, fence)["decision"]
            if decision != "CALL":
                raise LedgerError("pool create outcome needs observation")
            ref = adapter.create_pool(job_id, POOL_TENANT,
                                      {"fence": fence, "template": spec["template"],
                                       "network": spec["network"],
                                       "pool_key": key,
                                       "pool_profile": spec["profile"]})
            self.ledger.record_runtime(job_id, "cube", ref, self.worker, fence)
            if not self.ledger.check_lease(job_id, self.worker, fence):
                raise LedgerError("pool create lease lost")
            result = adapter.run(ref, "python3 -c 'print(1)'", timeout=20)
            if result.get("exit_code") != 0:
                raise RuntimeError("pool readiness command failed")
            if self._fingerprint(adapter, spec) != spec["template_fingerprint"]:
                raise RuntimeError("pool template generation changed during preparation")
            self.ledger.confirm_effect(job_id, "run", self.worker, fence, {"ready": True})
            with self.ledger._tx() as con:
                rows = con.run(
                    """SELECT state FROM runtime_pool_entries WHERE id=:i FOR UPDATE""", i=entry)
                if not rows or rows[0][0] != "CREATING":
                    return False
                self.ledger._require_owner(con, job_id, self.worker, fence)
                con.run(
                    """UPDATE runtime_pool_entries SET state='READY',runtime_ref=:r,
                           profile=:p,updated_at=now(),
                           expires_at=now()+make_interval(secs => :ttl)
                        WHERE id=:i AND expires_at>now()""",
                    r=ref, i=entry, p=spec["profile"],
                    ttl=spec.get("ready_ttl", config.CUBE_WARM_POOL_TTL))
            return True
        except Exception:
            log.exception("pool guest preparation failed")
            if auto:
                # Only a call that never registered an external effect can be
                # retired locally; anything after begin_effect is reconciled
                # by discovery via _resume_creating.
                job = self._get_job(job_id) or {}
                effect = self.ledger.effect_state(job_id, "run")
                if not job.get("runtime_ref") and effect is None:
                    self._retire(entry, job_id, fence)
                    return False
                try:
                    self._handle_uncertain_create(entry, job_id, fence, spec, adapter)
                except Exception:
                    log.exception("uncertain create reconciliation failed for %s", job_id)
                return False
            self._retire(entry, job_id, fence)
            return False

    def _resume_creating(self, spec_map):
        with self.ledger._tx(privileged=True) as con:
            entries = con.run(
                """SELECT id,job_id,holder_worker,holder_fence,pool_key,
                          GREATEST(EXTRACT(EPOCH FROM (now()-updated_at)),0)
                     FROM runtime_pool_entries
                    WHERE state='CREATING' AND holder_worker=:w
                    ORDER BY created_at""", w=self.worker)
        for entry, job_id, holder, fence, key, age in entries:
            job = self._get_job(job_id)
            if not job:
                continue
            if job.get("state") not in ("CLAIMED", "RUNNING"):
                continue
            if (job.get("owner") != self.worker
                    or int(job.get("fence_token") or 0) != int(fence)):
                continue
            if not self.ledger.check_lease(job_id, self.worker, fence):
                continue
            spec = spec_map.get(key)
            if spec is None:
                if job.get("runtime_ref") or not self.ledger.effect_state(job_id, "run"):
                    self._retire(entry, job_id, fence)
                continue
            adapter = self.adapter_factory("cube", {})
            try:
                refs = self._find_sandboxes(adapter, job_id)
            except Exception:
                continue
            if len(refs) > 1:
                keep = job.get("runtime_ref") if job.get("runtime_ref") in refs else refs[0]
                failed = False
                for extra in refs:
                    if extra == keep:
                        continue
                    try:
                        result = adapter.delete(extra)
                        if result is False:
                            raise RuntimeError("duplicate deletion unconfirmed")
                        log.info("cube pool removed duplicate sandbox %s for %s",
                                 extra, job_id)
                    except Exception:
                        log.exception("duplicate sandbox cleanup failed for %s", extra)
                        failed = True
                        break
                if failed:
                    continue
                refs = [keep]
            ref = job.get("runtime_ref") or (refs[0] if refs else None)
            if ref:
                if not job.get("runtime_ref"):
                    try:
                        self.ledger.record_runtime(
                            job_id, "cube", ref, self.worker, fence)
                    except LedgerError:
                        continue
                try:
                    info = adapter.inspect(ref) or {}
                except Exception:
                    info = {"status": "unknown"}
                status = info.get("status")
                if status == "alive":
                    effect = self.ledger.effect_state(job_id, "run")
                    if not effect or effect.get("state") != "CONFIRMED":
                        try:
                            if self._fingerprint(adapter, spec) != spec["template_fingerprint"]:
                                raise RuntimeError("pool template generation changed")
                            result = adapter.run(ref, "python3 -c 'print(1)'", timeout=20)
                            if result.get("exit_code") != 0:
                                raise RuntimeError("pool readiness command failed")
                            if self._fingerprint(adapter, spec) != spec["template_fingerprint"]:
                                raise RuntimeError("pool template generation changed during preparation")
                            self.ledger.confirm_effect(
                                job_id, "run", self.worker, fence, {"ready": True})
                        except Exception:
                            log.exception("resumed pool guest preparation failed")
                            try:
                                self._retire(entry, job_id, fence)
                            except Exception:
                                log.exception("retiring failed pool guest failed")
                            continue
                    try:
                        with self.ledger._tx(privileged=True) as con:
                            rows = con.run(
                                """SELECT state FROM runtime_pool_entries
                                    WHERE id=:i FOR UPDATE""", i=entry)
                            if not rows or rows[0][0] != "CREATING":
                                continue
                            self.ledger._require_owner(
                                con, job_id, self.worker, fence)
                            con.run(
                                """UPDATE runtime_pool_entries SET state='READY',
                                       runtime_ref=:r,profile=:p,updated_at=now(),
                                       expires_at=now()+make_interval(secs => :ttl)
                                    WHERE id=:i""",
                                r=ref, i=entry, p=spec["profile"],
                                ttl=spec.get("ready_ttl", config.CUBE_WARM_POOL_TTL))
                        log.info("cube pool resumed create %s for %s", ref, job_id)
                    except LedgerError:
                        continue
                    continue
                if status in ("missing", "completed"):
                    self._retire(entry, job_id, fence)
                else:
                    log.warning("cube pool guest %s state unknown; retaining obligation", ref)
                continue
            # No sandbox exists in Cube.  Wait a reconciliation grace period
            # after the last attempt before retrying creation.
            try:
                fingerprint = self._fingerprint(adapter, spec)
            except Exception:
                fingerprint = None
            if fingerprint is not None and fingerprint != spec["template_fingerprint"]:
                self._retire(entry, job_id, fence)
                continue
            grace = float(getattr(config, "CUBE_POOL_CREATE_RECOVERY_SECONDS", 15))
            if float(age) < grace:
                continue
            try:
                with self.ledger._tx(privileged=True) as con:
                    updated = con.run(
                        """UPDATE runtime_pool_entries SET updated_at=now(),
                               expires_at=now()+make_interval(secs => :ttl)
                            WHERE id=:i AND state='CREATING' RETURNING id""",
                        i=entry, ttl=spec.get("ready_ttl", config.CUBE_WARM_POOL_TTL))
                    if not updated:
                        continue
                self.ledger.heartbeat(job_id, self.worker, fence)
                ref = adapter.create_pool(
                    job_id, POOL_TENANT,
                    {"fence": fence, "template": spec["template"],
                     "network": spec["network"], "pool_key": key,
                     "pool_profile": spec["profile"]})
                self.ledger.record_runtime(job_id, "cube", ref, self.worker, fence)
                log.info("cube pool retried create %s for %s", ref, job_id)
            except Exception:
                log.exception("cube pool create retry failed for %s; will re-observe",
                              job_id)
        return None

    def _reconcile_orphan_creates(self):
        """Resolve pool creates whose controller died with an unknown result.

        Only entries linked to a terminal, unreleased parent job with no
        recorded runtime_ref and an UNKNOWN effect are considered.  Discovery
        is restricted to Cube metadata for that exact job id, so foreign
        Sandboxes are never touched.  If a Sandbox is found, deletion must be
        confirmed before release; if Cube is empty, the UNKNOWN effect is
        closed only after the recovery grace window.
        """
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT e.id,e.job_id,e.state,
                          GREATEST(EXTRACT(EPOCH FROM (now()-j.updated_at)),0),
                          fx.fence_token
                     FROM runtime_pool_entries e
                     JOIN ledger_jobs j ON j.id=e.job_id
                     JOIN ledger_effects fx
                       ON fx.job_id=j.id AND fx.effect_key='run'
                    WHERE e.state IN ('CREATING','RETIRING')
                      AND j.state IN ('SUCCEEDED','FAILED','CANCELLED')
                      AND j.release_state IN ('PENDING','FAILED')
                      AND j.runtime_ref IS NULL
                      AND fx.state='UNKNOWN'
                    ORDER BY j.updated_at""")
        grace = float(getattr(config, "CUBE_POOL_CREATE_RECOVERY_SECONDS", 15))
        for entry, job_id, state, age, effect_fence in rows:
            try:
                adapter = self.adapter_factory("cube", {})
                refs = self._find_sandboxes(adapter, job_id)
            except Exception:
                log.exception("orphan cube create discovery failed for %s", job_id)
                continue
            if refs:
                deleted = []
                failed = False
                for ref in refs:
                    try:
                        result = adapter.delete(ref)
                        if result is False:
                            raise RuntimeError("deletion not confirmed")
                        deleted.append(ref)
                    except Exception:
                        log.exception(
                            "orphan cube sandbox delete failed for %s/%s",
                            job_id, ref)
                        failed = True
                        break
                if failed:
                    # Any already-confirmed deletion is safe; the release
                    # obligation stays open until all refs are confirmed gone.
                    continue
                try:
                    self.ledger.resolve_unknown_effect(
                        job_id, "run", effect_fence, True,
                        {"discovered": deleted})
                except LedgerError:
                    pass
                try:
                    self.ledger.release_succeeded(job_id)
                except LedgerError:
                    pass
                log.info("orphan cube create %s deleted %s and released",
                         job_id, deleted)
                continue
            if float(age) < grace:
                continue
            try:
                self.ledger.resolve_unknown_effect(
                    job_id, "run", effect_fence, False)
                self.ledger.release_succeeded(job_id)
                log.info("orphan cube create %s verified absent in Cube; released",
                         job_id)
            except LedgerError:
                log.exception("orphan cube create release failed for %s", job_id)

    def _state_counts(self, key):
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT state,count(*) FROM runtime_pool_entries
                    WHERE pool_key=:k GROUP BY state""", k=key)
        return {row[0]: int(row[1]) for row in rows}

    def _reclaim_idle(self, spec, limit):
        if limit <= 0:
            return 0
        with self.ledger._tx(privileged=True) as con:
            rows = con.run(
                """SELECT id,job_id,holder_worker,holder_fence
                     FROM runtime_pool_entries
                    WHERE pool_key=:k AND state='READY' AND expires_at>now()
                    ORDER BY created_at LIMIT :n""", k=spec["key"], n=int(limit))
        reclaimed = 0
        for entry, job_id, holder, fence in rows:
            if holder != self.worker:
                continue
            if self._retire(entry, job_id, fence):
                reclaimed += 1
        return reclaimed

    def _warn_target(self, key, message):
        now = time.time()
        last = self._stale_logged.get(key, 0)
        if now - last >= 30:
            log.warning(message)
            self._stale_logged[key] = now

    def _reconcile_spec(self, spec):
        key = spec["key"]
        row = cube_target(self.ledger, key)
        if not row:
            self._down_since.pop(key, None)
            self._warn_target(key, "cube pool %s has no target; not scaling" % spec["name"])
            return
        max_age = float(getattr(config, "CUBE_POOL_TARGET_MAX_AGE_SECONDS", 180))
        if row["age_seconds"] > max_age:
            self._down_since.pop(key, None)
            self._warn_target(
                key, "cube pool %s target is stale (%.1fs > %.0fs); not scaling"
                % (spec["name"], row["age_seconds"], max_age))
            return
        desired = int(row["desired"])
        if desired < 0:
            self._down_since.pop(key, None)
            self._warn_target(key, "cube pool %s target invalid; not scaling" % spec["name"])
            return
        want = max(spec["min_replicas"],
                   min(spec["max_replicas"], desired))
        counts = self._state_counts(key)
        capacity = sum(counts.get(state, 0) for state in (
            "CREATING", "READY", "CLAIMED", "RETIRING"))
        if want > capacity:
            self._down_since.pop(key, None)
            need = want - capacity
            for _ in range(need):
                reserved = self._reserve(spec, limit=want)
                if not reserved:
                    break
                if not self._populate(reserved, spec):
                    break
            return
        if want == capacity:
            self._down_since.pop(key, None)
            return
        delay = int(spec.get("scale_down_delay_seconds",
                              config.CUBE_POOL_SCALE_DOWN_DELAY_SECONDS))
        now = time.monotonic()
        timer = self._down_since.get(key)
        if delay > 0:
            if not timer or timer.get("target") != want:
                self._down_since[key] = {"target": want, "since": now}
                return
            if now - timer["since"] < delay:
                return
        reclaimed = self._reclaim_idle(spec, capacity - want)
        if reclaimed:
            log.info("cube pool %s reclaimed %s idle guest(s) toward target %s",
                     spec["name"], reclaimed, want)

    def _reconcile_auto(self):
        specs = pool_specs()
        if not specs:
            return
        spec_map = {spec["key"]: spec for spec in specs}
        try:
            self._reconcile_orphan_creates()
        except Exception:
            log.exception("cube pool orphan create reconciliation failed")
        try:
            self._resume_creating(spec_map)
        except Exception:
            log.exception("cube pool create reconciliation failed")
        for spec in specs:
            try:
                self._reconcile_spec(spec)
            except Exception:
                log.exception("cube pool reconcile failed for %s", spec["name"])

    def _sync(self):
        auto = autoscale_enabled()
        specs = pool_specs()
        current_keys = ({spec["key"] for spec in specs} if auto
                        else {pool_key()})
        active_enabled = enabled()
        with self.ledger._tx(privileged=True) as con:
            entries = con.run(
                """SELECT id,job_id,holder_worker,holder_fence,state,
                          expires_at>now(),pool_key,claimed_job_id
                     FROM runtime_pool_entries
                    WHERE state IN ('CREATING','READY','RETIRING','CLAIMED')""")
        for entry, job_id, holder, fence, state, fresh, key, claimed_job in entries:
            if state == "CLAIMED":
                # Single-use guest: it belongs to the claiming task until that
                # task's release path confirms the runtime is gone.
                claimed = (self._get_job(claimed_job) if claimed_job else None)
                if (not claimed or (
                        claimed.get("state") in ("SUCCEEDED", "FAILED", "CANCELLED")
                        and claimed.get("release_state") in ("RELEASED", "NONE"))):
                    with self.ledger._tx(privileged=True) as con:
                        con.run(
                            """UPDATE runtime_pool_entries SET state='RETIRED',
                                   updated_at=now()
                               WHERE id=:i AND state='CLAIMED'""", i=entry)
                continue
            job = self._get_job(job_id)
            if not job:
                log.error("pool entry has no ledger owner")
                continue
            never_created = (job["state"] in ("SUCCEEDED", "FAILED", "CANCELLED")
                             and job["release_state"] == "NONE" and not job.get("runtime_ref")
                             and not self.ledger.effect_state(job_id, "run"))
            if job["release_state"] == "RELEASED" or never_created:
                with self.ledger._tx(privileged=True) as con:
                    con.run(
                        """UPDATE runtime_pool_entries SET state='RETIRED',updated_at=now()
                            WHERE id=:i AND state IN ('CREATING','READY','RETIRING')""", i=entry)
                continue
            if holder != self.worker:
                continue
            if (state == "RETIRING" or not fresh or key not in current_keys
                    or not active_enabled):
                self._retire(entry, job_id, fence)
                continue
            try:
                self.ledger.heartbeat(job_id, self.worker, fence)
            except LedgerError:
                self._retire(entry, job_id, fence)

    def _get_job(self, job_id):
        getter = getattr(self.ledger, "get_privileged", None) or self.ledger.get
        return getter(job_id)

    def reconcile_once(self):
        self._sync()
        if autoscale_enabled():
            self._reconcile_auto()
        elif enabled():
            reserved = self._reserve()
            if reserved:
                self._populate(reserved)

    def loop(self):
        while True:
            try:
                self.reconcile_once()
            except Exception:
                log.exception("pool maintenance pass failed")
            if autoscale_enabled():
                sleep = config.CUBE_POOL_AUTOSCALE_INTERVAL_SECONDS
            else:
                sleep = 1 if config.CUBE_WARM_POOL_TARGET else 10
            time.sleep(sleep)
