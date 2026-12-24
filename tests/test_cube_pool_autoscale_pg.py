"""v72.2 Cube pool autoscaling integration contracts (dedicated *_test DB)."""
import json
import os
import threading
import time
import unittest
from unittest import mock

import provider.task_ledger as L
from agentone import config, container_pool, warm_pool, worker

DSN = os.environ.get("LEDGER_DSN")


class FakeCubeAdapter:
    """Deterministic Cube SDK stand-in with injectable create/delete faults."""

    def __init__(self, fingerprints=None):
        self.fingerprints = fingerprints or {
            "tpl-a": "fp-a", "tpl-b": "fp-b"}
        self.sandboxes = {}
        self.create_calls = []
        self.delete_calls = []
        self.run_calls = []
        self.fingerprint_calls = []
        self.counter = 0
        self.fail_create = []   # list of modes: timeout_after, timeout_before, duplicate_after
        self.fail_delete = []   # list of modes: timeout_before, timeout_after
        self.lock = threading.Lock()

    def template_fingerprint(self, template=None):
        self.fingerprint_calls.append(template)
        template = template or config.CUBE_TEMPLATE_ID
        if template not in self.fingerprints:
            raise RuntimeError("template not ready")
        return self.fingerprints[template]

    def create_pool(self, job_id, tenant, spec):
        with self.lock:
            self.create_calls.append((job_id, tenant, dict(spec)))
            mode = self.fail_create.pop(0) if self.fail_create else None
            if mode == "timeout_before":
                raise TimeoutError("create timeout before request reached Cube")
            self.counter += 1
            ref = "sbx-%03d" % self.counter
            self.sandboxes[ref] = {
                "state": "alive", "template": spec.get("template"),
                "network": dict(spec.get("network") or {}),
                "metadata": {"agentone.pool_job": job_id,
                             "agentone.tenant": tenant,
                             "agentone.fence": str(spec.get("fence") or ""),
                             "agentone.pool_key": spec.get("pool_key", ""),
                             "agentone.template": spec.get("template", "")},
            }
            if mode == "duplicate_after":
                self.counter += 1
                dup = "sbx-%03d" % self.counter
                self.sandboxes[dup] = dict(self.sandboxes[ref])
                raise TimeoutError("create timeout after duplicate sandbox")
            if mode == "timeout_after":
                raise TimeoutError("create timeout after Cube created sandbox")
            return ref

    def run(self, ref, command, timeout=None):
        self.run_calls.append((ref, command, timeout))
        if ref not in self.sandboxes:
            return {"exit_code": -1, "stdout": "", "stderr": "sandbox not found"}
        return {"exit_code": 0, "stdout": "1\n", "stderr": ""}

    def inspect(self, ref):
        with self.lock:
            info = self.sandboxes.get(ref)
            if not info:
                return {"status": "missing"}
            if info.get("state") == "unknown":
                return {"status": "unknown"}
            return {"status": info.get("state", "alive")}

    def delete(self, ref):
        with self.lock:
            self.delete_calls.append(ref)
            mode = self.fail_delete.pop(0) if self.fail_delete else None
            if mode == "timeout_before":
                raise TimeoutError("delete timeout before request")
            if ref not in self.sandboxes:
                return True
            if mode == "timeout_after":
                self.sandboxes.pop(ref, None)
                raise TimeoutError("delete timeout after actual deletion")
            self.sandboxes.pop(ref, None)
            return True

    def find_by_job(self, job_id):
        refs = self.find_all_by_job(job_id)
        return refs[0] if refs else None

    def find_all_by_job(self, job_id):
        return [ref for ref, info in self.sandboxes.items()
                if info["metadata"].get("agentone.pool_job") == job_id
                or info["metadata"].get("agentone.job") == job_id]

    def list_managed(self):
        return [(info["metadata"].get("agentone.pool_job")
                 or info["metadata"].get("agentone.job"), ref, 1,
                 info["metadata"].get("agentone.fence"))
                for ref, info in self.sandboxes.items()]


def spec_list(*items):
    return json.dumps(list(items))


def make_spec(profile="default", template="tpl-a", fingerprint="fp-a",
              allow_out=("10.0.0.1/32",), **extra):
    value = {
        "name": "cube-" + profile,
        "profile": profile,
        "template": template,
        "template_fingerprint": fingerprint,
        "network": {"allow_internet_access": True,
                    "allow_out": list(allow_out),
                    "deny_out": ["0.0.0.0/0"]},
    }
    value.update(extra)
    return value


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping Cube pool autoscale tests")
class CubePoolAutoscaleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        from agentone.store import PlatformStore
        from agentone.product import ProductStore
        from agentone.policy import PolicyStore
        PlatformStore(cls.db).init()
        ProductStore(cls.db).init()
        warm_pool.init_schema(cls.db)
        container_pool.ContainerPool(cls.db).init()
        PolicyStore(cls.db).init()

    def setUp(self):
        with self.db._tx(privileged=True) as con:
            con.run("DELETE FROM runtime_pool_entries")
            con.run("DELETE FROM cube_pool_targets")
            con.run("DELETE FROM pool_targets")
            con.run("DELETE FROM ledger_events")
            con.run("DELETE FROM ledger_observations")
            con.run("DELETE FROM ledger_effects")
            con.run("DELETE FROM ledger_jobs")
            con.run("DELETE FROM container_pool_entries")
        self.patches = []

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()

    def patch_config(self, **values):
        for key, value in values.items():
            patcher = mock.patch.object(config, key, value)
            patcher.start()
            self.patches.append(patcher)
        if "CUBE_POOL_CREATE_RECOVERY_SECONDS" not in values:
            patcher = mock.patch.object(
                config, "CUBE_POOL_CREATE_RECOVERY_SECONDS", 15)
            patcher.start()
            self.patches.append(patcher)

    def enable_auto(self, specs, **config_values):
        values = {
            "CUBE_POOL_AUTOSCALE": True,
            "CUBE_POOL_SPECS": spec_list(*specs),
            "CUBE_POOL_MIN": 0,
            "CUBE_POOL_MAX": 4,
            "CUBE_POOL_SCALE_DOWN_DELAY_SECONDS": 0,
            "CUBE_POOL_TARGET_MAX_AGE_SECONDS": 180,
            "CUBE_TEMPLATE_ID": "tpl-a",
            "CUBE_WARM_POOL_TARGET": 0,
            "CUBE_POOL_TEMPLATE_FINGERPRINT": "",
        }
        values.update(config_values)
        self.patch_config(**values)

    def set_target(self, spec, desired, stale=False):
        warm_pool._set_target(self.db, spec, desired, 0, 0)
        if stale:
            with self.db._tx(privileged=True) as con:
                con.run(
                    """UPDATE cube_pool_targets
                          SET updated_at=now()-interval '2 hours'
                        WHERE pool_key=:k""", k=spec["key"])

    def enqueue(self, tenant_id, payload, tenant="u-cube", kind="agent_turn"):
        from provider.task_ledger import tenant_context
        with tenant_context(tenant_id):
            return self.db.enqueue(kind, payload, tenant=tenant)

    def running_task(self, tenant_id="tenant-a", payload=None, owner="w1"):
        from provider.task_ledger import tenant_context
        payload = payload or {"kind": "agent_turn", "runtime_kind": "cube",
                              "template": "tpl-a",
                              "pool_profile": "default"}
        job_id = self.enqueue(tenant_id, payload)
        with tenant_context(tenant_id):
            claimed = self.db.claim(owner, lease_seconds=60, job_id=job_id)
            self.db.start(job_id, owner, claimed["fence_token"])
        return job_id, owner, claimed["fence_token"]

    def complete_task(self, job_id, owner, fence, tenant_id="tenant-a",
                      ref=None):
        from provider.task_ledger import tenant_context
        with tenant_context(tenant_id):
            self.assertTrue(self.db.complete(job_id, owner, fence,
                                             {"ok": True}))
            if ref is not None:
                self.assertTrue(self.db.release_succeeded(
                    job_id, runtime_ref=ref))

    def active_entries(self):
        with self.db._tx(privileged=True) as con:
            rows = con.run(
                """SELECT id,pool_key,profile,state,runtime_ref,claimed_job_id
                     FROM runtime_pool_entries
                    WHERE state <> 'RETIRED' ORDER BY created_at""")
        return [dict(zip(("id", "pool_key", "profile", "state", "ref",
                          "claimed"), row)) for row in rows]

    def test_sizer_isolates_cube_profiles_and_container_targets(self):
        self.enable_auto([
            make_spec("default", "tpl-a", "fp-a"),
            make_spec("large", "tpl-a", "fp-a"),
        ])
        specs = warm_pool.pool_specs()
        default, large = specs
        for _ in range(6):
            self.enqueue("tenant-a", {"kind": "agent_turn",
                                      "runtime_kind": "cube",
                                      "template": "tpl-a",
                                      "pool_profile": "default"})
        for _ in range(2):
            self.enqueue("tenant-b", {"kind": "agent_turn",
                                      "runtime_kind": "cube",
                                      "template": "tpl-a",
                                      "pool_profile": "large"})
        applied = warm_pool.sizer_pass(self.db)
        self.assertEqual(applied[default["key"]]["pending"], 6)
        self.assertEqual(applied[large["key"]]["pending"], 2)
        self.assertEqual(applied[default["key"]]["desired"], 3)
        self.assertEqual(applied[large["key"]]["desired"], 1)
        pool = container_pool.ContainerPool(self.db)
        # Cube load must never touch same-name Container profile targets.
        worker._pool_sizer_pass(pool)
        container_targets = {row["profile"]: row for row in pool.targets()}
        self.assertEqual(container_targets["default"]["desired"], 0)
        self.assertEqual(container_targets["default"]["pending"], 0)
        self.assertEqual(warm_pool.cube_target(
            self.db, default["key"])["desired"], 3)
        for _ in range(4):
            self.enqueue("tenant-a", {"kind": "agent_turn",
                                      "runtime_kind": "container",
                                      "pool_profile": "default"})
        worker._pool_sizer_pass(pool)
        container_targets = {row["profile"]: row for row in pool.targets()}
        self.assertEqual(container_targets["default"]["pending"], 4)
        self.assertEqual(container_targets["default"]["desired"], 2)
        self.assertEqual(warm_pool.cube_target(
            self.db, default["key"])["pending"], 6)
        self.assertEqual(warm_pool.cube_target(
            self.db, default["key"])["desired"], 3)
        self.assertEqual(warm_pool.cube_target(
            self.db, large["key"])["desired"], 1)

    def test_auto_scale_up_claim_attribution_and_reconcile_idempotent(self):
        self.enable_auto([
            make_spec("default", "tpl-a", "fp-a"),
            make_spec("large", "tpl-b", "fp-b"),
        ])
        default, large = warm_pool.pool_specs()
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(default, 2)
        self.set_target(large, 1)
        manager.reconcile_once()
        self.assertEqual(len(adapter.create_calls), 3)
        entries = self.active_entries()
        self.assertEqual(len(entries), 3)
        self.assertTrue(all(e["state"] == "READY" for e in entries))
        by_key = {}
        for entry in entries:
            by_key.setdefault(entry["pool_key"], []).append(entry)
        self.assertEqual(len(by_key[default["key"]]), 2)
        self.assertEqual(len(by_key[large["key"]]), 1)
        for entry in entries:
            meta = adapter.sandboxes[entry["ref"]]["metadata"]
            self.assertEqual(meta["agentone.pool_key"], entry["pool_key"])
        # Repeated reconcile must not create duplicates.
        for _ in range(3):
            manager.reconcile_once()
        self.assertEqual(len(adapter.create_calls), 3)
        self.assertEqual(len(adapter.sandboxes), 3)

        # Claim only transfers a guest of the requesting pool spec.
        default_job, owner, fence = self.running_task(
            "tenant-a", {"kind": "agent_turn", "runtime_kind": "cube",
                         "template": "tpl-a", "pool_profile": "default"})
        ref = warm_pool.claim(self.db, default_job, owner, fence, spec=default)
        self.assertIsNotNone(ref)
        self.assertEqual(adapter.sandboxes[ref]["metadata"]["agentone.pool_key"],
                         default["key"])
        self.assertEqual(adapter.sandboxes[ref]["metadata"]["agentone.template"],
                         "tpl-a")
        self.assertEqual(self.db.get_privileged(default_job)["runtime_ref"], ref)
        self.assertEqual(len([e for e in self.active_entries()
                              if e["state"] == "CLAIMED"]), 1)
        # A large task cannot be given the remaining default guest.
        large_job, owner2, fence2 = self.running_task(
            "tenant-b", {"kind": "agent_turn", "runtime_kind": "cube",
                         "template": "tpl-b", "pool_profile": "large"},
            owner="w2")
        large_ref = warm_pool.claim(
            self.db, large_job, owner2, fence2, spec=large)
        self.assertIsNotNone(large_ref)
        self.assertEqual(adapter.sandboxes[large_ref]["metadata"]["agentone.pool_key"],
                         large["key"])
        self.assertEqual(adapter.sandboxes[large_ref]["metadata"]["agentone.template"],
                         "tpl-b")
        # Complete and release both tasks; claimed entries protect until released.
        from provider.task_ledger import tenant_context
        for job_id, owner_id, fence_token, claimed_ref, tenant_id in (
                (default_job, owner, fence, ref, "tenant-a"),
                (large_job, owner2, fence2, large_ref, "tenant-b")):
            with tenant_context(tenant_id):
                self.assertTrue(self.db.complete(
                    job_id, owner_id, fence_token, {"ok": True}))
            self.assertEqual(self.db.get_privileged(job_id)["release_state"],
                             "PENDING")
            self.assertEqual(adapter.delete(claimed_ref), True)
            with tenant_context(tenant_id):
                self.assertTrue(self.db.release_succeeded(
                    job_id, runtime_ref=claimed_ref))
        manager._sync()
        states = {e["ref"]: e["state"] for e in self.active_entries()}
        self.assertTrue(all(state == "READY" for state in states.values()))

    def test_scale_down_delay_min_and_max_protect_claimed(self):
        self.enable_auto([
            make_spec("default", "tpl-a", "fp-a", min_replicas=1,
                      max_replicas=2, scale_down_delay_seconds=60),
        ], CUBE_POOL_MIN=0, CUBE_POOL_MAX=4)
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(spec, 9)
        manager.reconcile_once()
        self.assertEqual(len(self.active_entries()), 2)
        self.assertEqual(len(adapter.create_calls), 2)
        # Claim one long-running turn; lower target past min.
        long_job, owner, fence = self.running_task()
        claimed_ref = warm_pool.claim(
            self.db, long_job, owner, fence, spec=spec)
        self.assertIsNotNone(claimed_ref)
        claimed_entry = next(e for e in self.active_entries()
                             if e["ref"] == claimed_ref)
        self.assertEqual(claimed_entry["state"], "CLAIMED")
        self.set_target(spec, 0)
        # Delay has not elapsed yet: no reclaim.
        manager._reconcile_auto()
        self.assertEqual(len(self.active_entries()), 2)
        self.assertTrue(all(e["state"] in ("READY", "CLAIMED")
                            for e in self.active_entries()))
        # Backdate the scale-down timer past the configured delay.
        manager._down_since[spec["key"]] = {
            "target": 1, "since": time.monotonic() - 120}
        manager._reconcile_auto()
        # min_replicas=1 and one CLAIMED guest => capacity 2, want 1, but the
        # only idle READY guest must be reclaimed; nothing claimed is touched.
        entries = {e["ref"]: e for e in self.active_entries()}
        self.assertEqual(entries[claimed_ref]["state"], "CLAIMED")
        idle = [e for ref, e in entries.items() if ref != claimed_ref]
        self.assertEqual(len(idle), 1)
        self.assertEqual(idle[0]["state"], "RETIRING")
        self.assertIn(idle[0]["ref"], adapter.sandboxes)
        # Release obligation exists but is not RELEASED until Cube confirms.
        with self.db._tx(privileged=True) as con:
            rows = con.run(
                """SELECT j.id,j.state,j.release_state
                     FROM runtime_pool_entries e
                     JOIN ledger_jobs j ON j.id=e.job_id
                    WHERE e.id=:i""", i=idle[0]["id"])[0]
        self.assertEqual((rows[1], rows[2]), ("FAILED", "PENDING"))
        before = len(adapter.sandboxes)
        for row in self.db.list_unreleased():
            worker.release_unreleased(
                self.db, row,
                adapter_factory=lambda kind, payload: adapter)
        manager._sync()
        entries = {e["ref"]: e for e in self.active_entries()}
        self.assertNotIn(idle[0]["ref"], entries)
        self.assertEqual(len(adapter.sandboxes), before - 1)
        # Long claimed task still alive and protected.
        self.assertEqual(entries[claimed_ref]["state"], "CLAIMED")
        self.assertIn(claimed_ref, adapter.sandboxes)
        self.assertEqual(adapter.delete_calls, [idle[0]["ref"]])
        # Complete and release the long task; entry retires.
        from provider.task_ledger import tenant_context
        with tenant_context("tenant-a"):
            self.assertTrue(self.db.complete(long_job, owner, fence,
                                             {"ok": True}))
        self.assertEqual(adapter.delete(claimed_ref), True)
        with tenant_context("tenant-a"):
            self.assertTrue(self.db.release_succeeded(
                long_job, runtime_ref=claimed_ref))
        manager._sync()
        self.assertEqual(self.active_entries(), [])
        self.assertEqual(adapter.sandboxes, {})

    def test_create_timeout_after_actual_create_is_discovered_without_duplicate(self):
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")],
                         CUBE_POOL_CREATE_RECOVERY_SECONDS=0)
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        adapter.fail_create = ["timeout_after"]
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(spec, 1)
        with mock.patch.object(warm_pool.log, "exception"):
            manager.reconcile_once()
        self.assertEqual(len(adapter.create_calls), 1)
        self.assertEqual(len(adapter.sandboxes), 1)
        self.assertEqual(adapter.delete_calls, [])
        entries = self.active_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["state"], "CREATING")
        manager.reconcile_once()
        self.assertEqual(len(adapter.create_calls), 1)
        self.assertEqual(len(adapter.sandboxes), 1)
        entry = self.active_entries()[0]
        self.assertEqual(entry["state"], "READY")
        self.assertEqual(entry["ref"], next(iter(adapter.sandboxes)))
        with self.db._tx(privileged=True) as con:
            row = con.run(
                """SELECT job_id,state FROM runtime_pool_entries WHERE id=:i""",
                i=entry["id"])[0]
            parent = self.db.get_privileged(row[0])
        self.assertEqual(adapter.run_calls[0][0], entry["ref"])
        self.assertEqual(parent["release_state"], "NONE")
        self.assertEqual(self.db.effect_state(row[0], "run")["state"],
                         "CONFIRMED")

    def test_create_timeout_before_create_retries_after_reconciliation_grace(self):
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")],
                         CUBE_POOL_CREATE_RECOVERY_SECONDS=0)
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        adapter.fail_create = ["timeout_before"]
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(spec, 1)
        with mock.patch.object(warm_pool.log, "exception"):
            manager.reconcile_once()
        self.assertEqual(len(adapter.create_calls), 1)
        self.assertEqual(adapter.sandboxes, {})
        manager.reconcile_once()
        self.assertEqual(len(adapter.create_calls), 2)
        self.assertEqual(len(adapter.sandboxes), 1)
        manager.reconcile_once()
        entries = self.active_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["state"], "READY")
        self.assertEqual(len(adapter.sandboxes), 1)
        self.assertEqual(adapter.delete_calls, [])

    def test_duplicate_created_on_timeout_is_cleaned_and_foreign_kept(self):
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")],
                         CUBE_POOL_CREATE_RECOVERY_SECONDS=0)
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        adapter.sandboxes["foreign-1"] = {
            "state": "alive", "template": "tpl-a",
            "network": {}, "metadata": {"agentone.job": "unrelated-job"}}
        adapter.fail_create = ["duplicate_after"]
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(spec, 1)
        with mock.patch.object(warm_pool.log, "exception"):
            manager.reconcile_once()
        self.assertEqual(len(adapter.create_calls), 1)
        self.assertIn("foreign-1", adapter.sandboxes)
        self.assertEqual(len([ref for ref in adapter.sandboxes
                              if ref != "foreign-1"]), 1)
        self.assertEqual(len(adapter.delete_calls), 1)
        self.assertNotIn("foreign-1", adapter.delete_calls)
        manager.reconcile_once()
        entries = self.active_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["state"], "READY")
        self.assertIn("foreign-1", adapter.sandboxes)
        self.assertEqual(len(adapter.sandboxes), 2)

    def test_delete_timeout_retries_and_never_marks_released_early(self):
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")])
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(spec, 1)
        manager.reconcile_once()
        ref = self.active_entries()[0]["ref"]
        adapter.fail_delete = ["timeout_before"]
        self.set_target(spec, 0)
        manager._reconcile_auto()
        with self.db._tx(privileged=True) as con:
            parent_id = con.run(
                "SELECT job_id FROM runtime_pool_entries WHERE runtime_ref=:r",
                r=ref)[0][0]
        row = next(r for r in self.db.list_unreleased() if r[0] == parent_id)
        worker.release_unreleased(
            self.db, row, adapter_factory=lambda kind, payload: adapter)
        self.assertEqual(self.db.get_privileged(parent_id)["release_state"],
                         "FAILED")
        manager._sync()
        self.assertEqual(self.active_entries()[0]["state"], "RETIRING")
        self.assertIn(ref, adapter.sandboxes)
        # Retry confirms deletion, then ledger RELEASED and entry RETIRED.
        row = next(r for r in self.db.list_unreleased() if r[0] == parent_id)
        worker.release_unreleased(
            self.db, row, adapter_factory=lambda kind, payload: adapter)
        self.assertEqual(self.db.get_privileged(parent_id)["release_state"],
                         "RELEASED")
        self.assertNotIn(ref, adapter.sandboxes)
        manager._sync()
        self.assertEqual(self.active_entries(), [])
        self.assertEqual(adapter.delete_calls, [ref, ref])
        # Delete timeout after Cube actually removed the guest: still not
        # RELEASED on the first failure, second confirms missing.
        self.set_target(spec, 1)
        manager._reconcile_auto()
        ref2 = self.active_entries()[0]["ref"]
        adapter.fail_delete = ["timeout_after"]
        self.set_target(spec, 0)
        manager._reconcile_auto()
        with self.db._tx(privileged=True) as con:
            parent2 = con.run(
                "SELECT job_id FROM runtime_pool_entries WHERE runtime_ref=:r",
                r=ref2)[0][0]
        row = next(r for r in self.db.list_unreleased() if r[0] == parent2)
        worker.release_unreleased(
            self.db, row, adapter_factory=lambda kind, payload: adapter)
        self.assertEqual(self.db.get_privileged(parent2)["release_state"],
                         "FAILED")
        self.assertNotIn(ref2, adapter.sandboxes)
        manager._sync()
        self.assertEqual(self.active_entries()[0]["state"], "RETIRING")
        row = next(r for r in self.db.list_unreleased() if r[0] == parent2)
        worker.release_unreleased(
            self.db, row, adapter_factory=lambda kind, payload: adapter)
        self.assertEqual(self.db.get_privileged(parent2)["release_state"],
                         "RELEASED")
        manager._sync()
        self.assertEqual(self.active_entries(), [])

    def test_stale_or_missing_target_does_not_scale_or_destroy(self):
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")])
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        with mock.patch.object(warm_pool.log, "warning"):
            manager.reconcile_once()
        self.assertEqual(adapter.create_calls, [])
        self.set_target(spec, 1)
        manager.reconcile_once()
        self.assertEqual(len(self.active_entries()), 1)
        self.set_target(spec, 0, stale=True)
        with mock.patch.object(warm_pool.log, "warning"):
            manager.reconcile_once()
        entry = self.active_entries()[0]
        self.assertEqual(entry["state"], "READY")
        self.assertEqual(len(adapter.sandboxes), 1)

    def test_controller_restart_discovers_old_guest_and_converges(self):
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")])
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager1 = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(spec, 1)
        manager1.reconcile_once()
        old_ref = self.active_entries()[0]["ref"]
        with self.db._tx(privileged=True) as con:
            old_parent = con.run(
                "SELECT job_id FROM runtime_pool_entries WHERE runtime_ref=:r",
                r=old_ref)[0][0]
        # New manager process starts before old lease is reaped: it must not
        # create a duplicate to fill the same target slot.
        manager2 = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        manager2.reconcile_once()
        self.assertEqual(len(adapter.create_calls), 1)
        self.assertEqual(len(adapter.sandboxes), 1)
        # Old controller lease expires; existing reconciler terminates the
        # unadoptable pool reservation and releases it after Cube absence.
        with self.db._tx(privileged=True) as con:
            con.run(
                """UPDATE ledger_jobs SET lease_until=now()-interval '1 second'
                    WHERE id=:j""", j=old_parent)
        self.db.expire_leases()
        with self.db._tx(privileged=True) as con:
            con.run(
                """UPDATE ledger_jobs SET updated_at=now()-interval '10 seconds'
                    WHERE id=:j""", j=old_parent)
        jobs = self.db.list_recovering()
        self.assertEqual([j["id"] for j in jobs], [old_parent])
        worker.reconcile_recovering(
            self.db, jobs[0],
            adapter_factory=lambda kind, payload: adapter)
        self.assertEqual(self.db.get_privileged(old_parent)["release_state"],
                         "RELEASED")
        self.assertNotIn(old_ref, adapter.sandboxes)
        manager2._sync()
        manager2.reconcile_once()
        entries = self.active_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["state"], "READY")
        self.assertNotEqual(entries[0]["ref"], old_ref)
        self.assertEqual(len(adapter.sandboxes), 1)
        self.assertEqual(len(adapter.create_calls), 2)

    def test_cube_specs_with_network_fingerprint_never_cross_claim(self):
        self.enable_auto([
            make_spec("default", "tpl-a", "fp-a", ("10.0.0.1/32",)),
            make_spec("second", "tpl-a", "fp-a", ("10.0.0.2/32",)),
        ])
        specs = warm_pool.pool_specs()
        self.assertEqual(len(specs), 2)
        self.assertNotEqual(specs[0]["network_fingerprint"],
                            specs[1]["network_fingerprint"])
        self.assertNotEqual(specs[0]["key"], specs[1]["key"])
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        for spec in specs:
            self.set_target(spec, 1)
        manager.reconcile_once()
        self.assertEqual(len(adapter.sandboxes), 2)
        for spec in specs:
            entry = next(e for e in self.active_entries()
                         if e["pool_key"] == spec["key"])
            self.assertEqual(adapter.sandboxes[entry["ref"]]["metadata"]
                             ["agentone.pool_key"], spec["key"])
            self.assertEqual(adapter.sandboxes[entry["ref"]]["network"],
                             spec["network"])
        default_job, owner, fence = self.running_task()
        ref = warm_pool.claim(self.db, default_job, owner, fence,
                              spec=specs[0])
        self.assertEqual(adapter.sandboxes[ref]["metadata"]["agentone.pool_key"],
                         specs[0]["key"])
        self.assertNotEqual(adapter.sandboxes[ref]["metadata"]["agentone.pool_key"],
                            specs[1]["key"])

    def test_controller_crash_uncertain_create_reconciles_late_sandbox(self):
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")],
                         CUBE_POOL_CREATE_RECOVERY_SECONDS=30)
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        adapter.sandboxes["foreign-2"] = {
            "state": "alive", "template": "tpl-a",
            "network": {}, "metadata": {"agentone.job": "foreign-job"}}
        manager1 = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        entry, job_id, fence, key = manager1._reserve(spec, limit=1)
        self.db.begin_effect(job_id, "run", key, manager1.worker, fence)
        # Controller dies before observing the create result or runtime ref.
        with self.db._tx(privileged=True) as con:
            con.run(
                """UPDATE ledger_jobs SET lease_until=now()-interval '1 second'
                    WHERE id=:j""", j=job_id)
        self.db.expire_leases()
        with self.db._tx(privileged=True) as con:
            con.run(
                """UPDATE ledger_jobs SET updated_at=now()-interval '10 seconds'
                    WHERE id=:j""", j=job_id)
        job = next(j for j in self.db.list_recovering() if j["id"] == job_id)
        worker.reconcile_recovering(
            self.db, job, adapter_factory=lambda kind, payload: adapter)
        parent = self.db.get_privileged(job_id)
        self.assertEqual((parent["state"], parent["release_state"],
                          parent["runtime_ref"]), ("FAILED", "PENDING", None))
        self.assertEqual(self.db.effect_state(job_id, "run")["state"],
                         "UNKNOWN")
        # The Cube create succeeds late, after the reconciler observed absence.
        late_ref = adapter.create_pool(
            job_id, warm_pool.POOL_TENANT,
            {"fence": fence, "template": spec["template"],
             "network": spec["network"], "pool_key": key})
        manager2 = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(spec, 1)
        manager2.reconcile_once()
        self.assertNotIn(late_ref, adapter.sandboxes)
        self.assertIn("foreign-2", adapter.sandboxes)
        self.assertEqual(self.db.get_privileged(job_id)["release_state"],
                         "RELEASED")
        self.assertEqual(self.db.effect_state(job_id, "run")["state"],
                         "CONFIRMED")
        manager2.reconcile_once()
        entries = self.active_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["state"], "READY")
        self.assertNotEqual(entries[0]["ref"], late_ref)
        self.assertEqual(len(adapter.sandboxes), 2)  # new guest + foreign-2
        self.assertEqual(adapter.delete_calls, [late_ref])

    def test_controller_crash_uncertain_create_absent_waits_grace_then_releases(self):
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")],
                         CUBE_POOL_CREATE_RECOVERY_SECONDS=30)
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager1 = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        entry, job_id, fence, key = manager1._reserve(spec, limit=1)
        self.db.begin_effect(job_id, "run", key, manager1.worker, fence)
        with self.db._tx(privileged=True) as con:
            con.run(
                """UPDATE ledger_jobs SET lease_until=now()-interval '1 second'
                    WHERE id=:j""", j=job_id)
        self.db.expire_leases()
        with self.db._tx(privileged=True) as con:
            con.run(
                """UPDATE ledger_jobs SET updated_at=now()-interval '10 seconds'
                    WHERE id=:j""", j=job_id)
        job = next(j for j in self.db.list_recovering() if j["id"] == job_id)
        worker.reconcile_recovering(
            self.db, job, adapter_factory=lambda kind, payload: adapter)
        manager2 = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        self.set_target(spec, 1)
        manager2.reconcile_once()
        # Within grace: no blind release, no new Sandbox created.
        parent = self.db.get_privileged(job_id)
        self.assertEqual((parent["state"], parent["release_state"]),
                         ("FAILED", "PENDING"))
        self.assertEqual(self.db.effect_state(job_id, "run")["state"],
                         "UNKNOWN")
        self.assertEqual(adapter.sandboxes, {})
        self.assertEqual(adapter.create_calls, [])
        # After the recovery window, Cube absence closes the UNKNOWN effect and
        # release obligation; next pass creates the target guest.
        with self.db._tx(privileged=True) as con:
            con.run(
                """UPDATE ledger_jobs SET updated_at=now()-interval '2 minutes'
                    WHERE id=:j""", j=job_id)
        manager2.reconcile_once()
        self.assertEqual(self.db.get_privileged(job_id)["release_state"],
                         "RELEASED")
        self.assertEqual(self.db.effect_state(job_id, "run")["state"],
                         "NOT_APPLIED")
        manager2.reconcile_once()
        entries = self.active_entries()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["state"], "READY")
        self.assertEqual(len(adapter.sandboxes), 1)
        self.assertEqual(adapter.delete_calls, [])

    def test_claim_and_reclaim_are_mutually_exclusive(self):
        from provider.task_ledger import tenant_context
        self.enable_auto([make_spec("default", "tpl-a", "fp-a")])
        spec = warm_pool.pool_specs()[0]
        adapter = FakeCubeAdapter()
        manager = warm_pool.CubePoolManager(
            self.db, lambda kind, payload: adapter)
        outcomes = []
        for _ in range(4):
            self.set_target(spec, 1)
            manager.reconcile_once()
            self.assertEqual(len([e for e in self.active_entries()
                                  if e["state"] == "READY"]), 1)
            job_id, owner, fence = self.running_task()
            barrier = threading.Barrier(3)
            result = {}

            def claim_once():
                barrier.wait(timeout=5)
                result["claim"] = warm_pool.claim(
                    self.db, job_id, owner, fence, spec=spec)

            def reclaim_once():
                barrier.wait(timeout=5)
                result["reclaim"] = manager._reclaim_idle(spec, 1)

            threads = [threading.Thread(target=claim_once),
                       threading.Thread(target=reclaim_once)]
            for thread in threads:
                thread.start()
            barrier.wait(timeout=5)
            for thread in threads:
                thread.join(timeout=10)
                self.assertFalse(thread.is_alive())
            entry = self.active_entries()[0]
            if result.get("claim"):
                self.assertEqual(result.get("reclaim"), 0)
                self.assertEqual(entry["state"], "CLAIMED")
                self.assertEqual(entry["ref"], result["claim"])
                self.assertIn(result["claim"], adapter.sandboxes)
                with tenant_context("tenant-a"):
                    self.assertTrue(self.db.complete(
                        job_id, owner, fence, {"ok": True}))
                self.assertTrue(adapter.delete(result["claim"]))
                with tenant_context("tenant-a"):
                    self.assertTrue(self.db.release_succeeded(
                        job_id, runtime_ref=result["claim"]))
                manager._sync()
                outcomes.append("claim")
            else:
                self.assertEqual(result.get("reclaim"), 1)
                self.assertEqual(entry["state"], "RETIRING")
                parent_id = self.db.get_privileged(job_id)  # task still RUNNING
                self.assertEqual(parent_id["state"], "RUNNING")
                with tenant_context("tenant-a"):
                    self.assertTrue(self.db.complete(
                        job_id, owner, fence, {"ok": True}))
                for row in self.db.list_unreleased():
                    worker.release_unreleased(
                        self.db, row,
                        adapter_factory=lambda kind, payload: adapter)
                manager._sync()
                outcomes.append("reclaim")
        self.assertTrue(set(outcomes) <= {"claim", "reclaim"})
        self.assertEqual(self.active_entries(), [])
