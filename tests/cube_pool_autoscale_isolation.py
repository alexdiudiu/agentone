"""Isolated v72.2 Cube pool autoscale acceptance (dedicated *_test PostgreSQL).

Uses the real Ledger and real warm_pool/CubePoolManager code with a
deterministic Cube SDK stand-in so create/delete timeouts and duplicate
responses can be injected without touching preview/production Cube resources.
Prints JSONL check records; exits non-zero on the first failed check.
"""
import json
import os
import sys
import time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from agentone import config, container_pool, warm_pool, worker
from agentone.product import ProductStore
from agentone.store import PlatformStore
from provider.task_ledger import Ledger, tenant_context
from test_cube_pool_autoscale_pg import (
    FakeCubeAdapter, make_spec, spec_list)

DSN = os.environ.get("LEDGER_DSN")
assert DSN, "LEDGER_DSN must point to a dedicated *_test PostgreSQL database"
db = Ledger(DSN)
assert db.current_database().endswith("_test"), db.current_database()
db.init_schema(reset=True)
PlatformStore(db).init()
ProductStore(db).init()
warm_pool.init_schema(db)
container_pool.ContainerPool(db).init()
results = []


def check(label, ok, **detail):
    record = {"check": label, "passed": bool(ok), **detail}
    results.append(record)
    print(json.dumps(record, ensure_ascii=False, default=str), flush=True)
    if not ok:
        raise RuntimeError(label)


def clean():
    with db._tx(privileged=True) as con:
        for table in ("runtime_pool_entries", "cube_pool_targets",
                      "pool_targets", "container_pool_entries",
                      "ledger_events", "ledger_observations",
                      "ledger_effects", "ledger_jobs"):
            con.run("DELETE FROM %s" % table)


def patch(values):
    holders = []
    for key, value in values.items():
        p = mock.patch.object(config, key, value)
        p.start()
        holders.append(p)
    return holders


def auto_env(specs, **extra):
    values = {
        "CUBE_POOL_AUTOSCALE": True,
        "CUBE_POOL_SPECS": spec_list(*specs),
        "CUBE_POOL_MIN": 0,
        "CUBE_POOL_MAX": 4,
        "CUBE_POOL_SCALE_DOWN_DELAY_SECONDS": 0,
        "CUBE_POOL_TARGET_MAX_AGE_SECONDS": 180,
        "CUBE_POOL_CREATE_RECOVERY_SECONDS": 15,
        "CUBE_TEMPLATE_ID": "tpl-a",
        "CUBE_WARM_POOL_TARGET": 0,
        "CUBE_POOL_TEMPLATE_FINGERPRINT": "",
    }
    values.update(extra)
    return patch(values)


def enqueue(tenant_id, payload):
    with tenant_context(tenant_id):
        return db.enqueue("agent_turn", payload, tenant="u-cube")


def running(payload, tenant_id="tenant-a", owner="w1"):
    job_id = enqueue(tenant_id, payload)
    with tenant_context(tenant_id):
        claimed = db.claim(owner, lease_seconds=60, job_id=job_id)
        db.start(job_id, owner, claimed["fence_token"])
    return job_id, owner, claimed["fence_token"]


def active_entries():
    with db._tx(privileged=True) as con:
        rows = con.run(
            """SELECT pool_key,profile,state,runtime_ref
                 FROM runtime_pool_entries WHERE state<>'RETIRED'""")
    return [dict(zip(("pool_key", "profile", "state", "ref"), row))
            for row in rows]


def set_target(spec, desired, stale=False):
    warm_pool._set_target(db, spec, desired, 0, 0)
    if stale:
        with db._tx(privileged=True) as con:
            con.run("""UPDATE cube_pool_targets SET updated_at=now()-interval '2 hours'
                        WHERE pool_key=:k""", k=spec["key"])


def release_unreleased(adapter):
    for row in db.list_unreleased():
        worker.release_unreleased(
            db, row, adapter_factory=lambda kind, payload: adapter)


try:
    # 1. Cross-tenant queue aggregation, per-pool targets, Container isolation.
    clean()
    holders = auto_env([
        make_spec("default", "tpl-a", "fp-a"),
        make_spec("large", "tpl-a", "fp-a"),
    ])
    try:
        for _ in range(4):
            enqueue("tenant-a", {"kind": "agent_turn", "runtime_kind": "cube",
                                 "template": "tpl-a", "pool_profile": "default"})
        for _ in range(2):
            enqueue("tenant-b", {"kind": "agent_turn", "runtime_kind": "cube",
                                 "template": "tpl-a", "pool_profile": "large"})
        specs = warm_pool.pool_specs()
        default, large = specs
        applied = warm_pool.sizer_pass(db)
        pool = container_pool.ContainerPool(db)
        worker._pool_sizer_pass(pool)
        container_rows = {row["profile"]: row for row in pool.targets()}
        check("sizer aggregates cross-tenant Cube queues and isolates Container",
              applied[default["key"]]["pending"] == 4
              and applied[large["key"]]["pending"] == 2
              and applied[default["key"]]["desired"] == 2
              and applied[large["key"]]["desired"] == 1
              and container_rows.get("default", {}).get("desired", 0) == 0
              and container_rows.get("default", {}).get("pending", 0) == 0
              and "large" not in container_rows,
              applied=applied, container=container_rows)
        for _ in range(3):
            enqueue("tenant-c", {"kind": "agent_turn",
                                 "runtime_kind": "container",
                                 "pool_profile": "default"})
        worker._pool_sizer_pass(pool)
        container_rows = {row["profile"]: row for row in pool.targets()}
        check("same-name Container workload only moves Container targets",
              container_rows["default"]["pending"] == 3
              and container_rows["default"]["desired"] == 2
              and warm_pool.cube_target(db, default["key"])["desired"] == 2
              and warm_pool.cube_target(db, large["key"])["desired"] == 1,
              container=container_rows,
              cube_default=warm_pool.cube_target(db, default["key"])["desired"],
              cube_large=warm_pool.cube_target(db, large["key"])["desired"])
    finally:
        for p in holders:
            p.stop()

    # 2. Distinct template/network pool identities never cross-claim.
    clean()
    holders = auto_env([
        make_spec("default", "tpl-a", "fp-a", ("10.0.0.1/32",)),
        make_spec("gpu", "tpl-b", "fp-b", ("10.0.0.2/32",)),
    ])
    try:
        specs = warm_pool.pool_specs()
        default, gpu = specs
        adapter = FakeCubeAdapter({"tpl-a": "fp-a", "tpl-b": "fp-b"})
        manager = warm_pool.CubePoolManager(db, lambda kind, payload: adapter)
        set_target(default, 1)
        set_target(gpu, 0)
        manager.reconcile_once()
        entries = active_entries()
        check("two Cube pool configs create only their own template/network",
              len(entries) == 1 and entries[0]["pool_key"] == default["key"]
              and adapter.sandboxes[entries[0]["ref"]]["metadata"]
              ["agentone.pool_key"] == default["key"]
              and adapter.sandboxes[entries[0]["ref"]]["network"]
              ["allow_out"] == ["10.0.0.1/32"],
              entries=entries,
              sandboxes={ref: info["metadata"] for ref, info in adapter.sandboxes.items()})
        gpu_job, owner, fence = running(
            {"kind": "agent_turn", "runtime_kind": "cube",
             "template": "tpl-b", "pool_profile": "gpu"})
        cross = warm_pool.claim(db, gpu_job, owner, fence, spec=gpu)
        default_job, owner2, fence2 = running(
            {"kind": "agent_turn", "runtime_kind": "cube",
             "template": "tpl-a", "pool_profile": "default"})
        hit = warm_pool.claim(db, default_job, owner2, fence2, spec=default)
        check("gpu task cannot claim default pool guest; default hits its own",
              cross is None and hit == entries[0]["ref"]
              and adapter.sandboxes[hit]["metadata"]["agentone.template"] == "tpl-a",
              cross=cross, hit=hit)
    finally:
        for p in holders:
            p.stop()

    # 3. Create timeout after actual create: discover, no duplicate.
    clean()
    holders = auto_env([make_spec("default", "tpl-a", "fp-a")],
                       CUBE_POOL_CREATE_RECOVERY_SECONDS=0)
    try:
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        adapter.fail_create = ["timeout_after"]
        manager = warm_pool.CubePoolManager(db, lambda kind, payload: adapter)
        set_target(spec, 1)
        with mock.patch.object(warm_pool.log, "exception"):
            manager.reconcile_once()
        manager.reconcile_once()
        entries = active_entries()
        check("Cube create timeout after creation converges without duplicate",
              len(adapter.create_calls) == 1 and len(adapter.sandboxes) == 1
              and adapter.delete_calls == [] and len(entries) == 1
              and entries[0]["state"] == "READY",
              create_calls=len(adapter.create_calls),
              sandboxes=list(adapter.sandboxes), entries=entries)
    finally:
        for p in holders:
            p.stop()

    # 4. Create timeout before creation: reconcile ledger then retry once.
    clean()
    holders = auto_env([make_spec("default", "tpl-a", "fp-a")],
                       CUBE_POOL_CREATE_RECOVERY_SECONDS=0)
    try:
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        adapter.fail_create = ["timeout_before"]
        manager = warm_pool.CubePoolManager(db, lambda kind, payload: adapter)
        set_target(spec, 1)
        with mock.patch.object(warm_pool.log, "exception"):
            manager.reconcile_once()
        check("create timeout before arrival creates no sandbox before retry",
              len(adapter.create_calls) == 1 and adapter.sandboxes == {}
              and len(active_entries()) == 1
              and active_entries()[0]["state"] == "CREATING",
              create_calls=len(adapter.create_calls),
              entries=active_entries())
        manager.reconcile_once()
        manager.reconcile_once()
        entries = active_entries()
        check("create retry converges to one READY sandbox",
              len(adapter.create_calls) == 2 and len(adapter.sandboxes) == 1
              and len(entries) == 1 and entries[0]["state"] == "READY",
              create_calls=len(adapter.create_calls),
              sandboxes=list(adapter.sandboxes), entries=entries)
    finally:
        for p in holders:
            p.stop()

    # 5. Duplicate sandbox on timeout is cleaned; foreign sandbox untouched.
    clean()
    holders = auto_env([make_spec("default", "tpl-a", "fp-a")],
                       CUBE_POOL_CREATE_RECOVERY_SECONDS=0)
    try:
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        adapter.sandboxes["foreign-iso"] = {
            "state": "alive", "template": "tpl-a", "network": {},
            "metadata": {"agentone.job": "foreign-job-iso"}}
        adapter.fail_create = ["duplicate_after"]
        manager = warm_pool.CubePoolManager(db, lambda kind, payload: adapter)
        set_target(spec, 1)
        with mock.patch.object(warm_pool.log, "exception"):
            manager.reconcile_once()
        manager.reconcile_once()
        entries = active_entries()
        check("duplicate sandbox is removed, foreign sandbox kept, pool ready",
              len(adapter.sandboxes) == 2 and "foreign-iso" in adapter.sandboxes
              and len(adapter.delete_calls) == 1
              and adapter.delete_calls[0] != "foreign-iso"
              and len(entries) == 1 and entries[0]["state"] == "READY",
              sandboxes=list(adapter.sandboxes), deletes=adapter.delete_calls,
              entries=entries)
    finally:
        for p in holders:
            p.stop()

    # 6. Delete timeout: no early release; retry confirms missing then RETIRED.
    clean()
    holders = auto_env([make_spec("default", "tpl-a", "fp-a")])
    try:
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(db, lambda kind, payload: adapter)
        set_target(spec, 1)
        manager.reconcile_once()
        ref = active_entries()[0]["ref"]
        adapter.fail_delete = ["timeout_before"]
        set_target(spec, 0)
        manager._reconcile_auto()
        with db._tx(privileged=True) as con:
            parent_id = con.run(
                "SELECT job_id FROM runtime_pool_entries WHERE runtime_ref=:r",
                r=ref)[0][0]
        row = next(r for r in db.list_unreleased() if r[0] == parent_id)
        worker.release_unreleased(
            db, row, adapter_factory=lambda kind, payload: adapter)
        manager._sync()
        check("delete timeout keeps release open and entry RETIRING",
              db.get_privileged(parent_id)["release_state"] == "FAILED"
              and active_entries()[0]["state"] == "RETIRING"
              and ref in adapter.sandboxes,
              release=db.get_privileged(parent_id)["release_state"],
              entries=active_entries())
        row = next(r for r in db.list_unreleased() if r[0] == parent_id)
        worker.release_unreleased(
            db, row, adapter_factory=lambda kind, payload: adapter)
        manager._sync()
        check("delete retry confirms missing, then RELEASED and RETIRED",
              db.get_privileged(parent_id)["release_state"] == "RELEASED"
              and ref not in adapter.sandboxes and active_entries() == [],
              release=db.get_privileged(parent_id)["release_state"],
              deletes=adapter.delete_calls)
    finally:
        for p in holders:
            p.stop()

    # 7. Delete timeout after actual removal still requires confirmation retry.
    clean()
    holders = auto_env([make_spec("default", "tpl-a", "fp-a")])
    try:
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(db, lambda kind, payload: adapter)
        set_target(spec, 1)
        manager.reconcile_once()
        ref = active_entries()[0]["ref"]
        adapter.fail_delete = ["timeout_after"]
        set_target(spec, 0)
        manager._reconcile_auto()
        with db._tx(privileged=True) as con:
            parent_id = con.run(
                "SELECT job_id FROM runtime_pool_entries WHERE runtime_ref=:r",
                r=ref)[0][0]
        row = next(r for r in db.list_unreleased() if r[0] == parent_id)
        worker.release_unreleased(
            db, row, adapter_factory=lambda kind, payload: adapter)
        manager._sync()
        check("delete timeout after disappearance is not falsely released",
              db.get_privileged(parent_id)["release_state"] == "FAILED"
              and active_entries()[0]["state"] == "RETIRING"
              and ref not in adapter.sandboxes,
              release=db.get_privileged(parent_id)["release_state"],
              entries=active_entries())
        row = next(r for r in db.list_unreleased() if r[0] == parent_id)
        worker.release_unreleased(
            db, row, adapter_factory=lambda kind, payload: adapter)
        manager._sync()
        check("missing-confirming delete retry releases and retires",
              db.get_privileged(parent_id)["release_state"] == "RELEASED"
              and active_entries() == [],
              release=db.get_privileged(parent_id)["release_state"])
    finally:
        for p in holders:
            p.stop()

    # 8. Stale/missing target: no scaling and no destruction.
    clean()
    holders = auto_env([make_spec("default", "tpl-a", "fp-a")])
    try:
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(db, lambda kind, payload: adapter)
        with mock.patch.object(warm_pool.log, "warning"):
            manager.reconcile_once()
        set_target(spec, 1)
        manager.reconcile_once()
        set_target(spec, 0, stale=True)
        with mock.patch.object(warm_pool.log, "warning"):
            manager.reconcile_once()
        entries = active_entries()
        check("missing or stale target does not scale or destroy idle guests",
              len(adapter.create_calls) == 1 and len(entries) == 1
              and entries[0]["state"] == "READY" and len(adapter.sandboxes) == 1,
              entries=entries, create_calls=len(adapter.create_calls))
    finally:
        for p in holders:
            p.stop()

    print(json.dumps({"isolated_suite": "cube_pool_autoscale",
                      "checks": len(results),
                      "passed": sum(1 for r in results if r["passed"])},
                     ensure_ascii=False), flush=True)
except Exception as exc:
    print(json.dumps({"isolated_suite": "cube_pool_autoscale",
                      "failed": "%s: %s" % (type(exc).__name__, exc)},
                     ensure_ascii=False), flush=True)
    raise
