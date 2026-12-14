"""Phase 1 hardening tests: orphan scan, completed runtime, unknown creation.

Requires LEDGER_DSN pointing at a test database (name must end with ``_test``).
Uses fake runtime adapters; no cluster access needed.
"""

import os
import time
import unittest

from provider import task_ledger as L
from agentone import worker

DSN = os.environ.get("LEDGER_DSN")


class FakeAdapter:
    def __init__(self, status="missing", found=None, find_error=False,
                 delete_error=False, items=None):
        self.status = status
        self.found = found
        self.find_error = find_error
        self.delete_error = delete_error
        self.items = items or []
        self.deleted = []

    def inspect(self, ref):
        return {"status": self.status}

    def delete(self, ref):
        if self.delete_error:
            raise RuntimeError("delete failed")
        self.deleted.append(ref)

    def find_by_job(self, job_id):
        if self.find_error:
            raise RuntimeError("discovery failed")
        return self.found

    def list_managed(self):
        return self.items


class BoomLedger:
    def get(self, job_id, *, across_tenants=False):
        raise RuntimeError("db down")


class FakeProduct:
    """Minimal product surface used by the adopt path."""

    def __init__(self, turns=None):
        self.turns = turns or {}
        self.executions = {}
        self.finished = []

    def turn_by_job(self, job_id):
        for turn in self.turns.values():
            if turn.get("job_id") == job_id:
                return turn
        return None

    def get_turn(self, turn_id):
        return self.turns.get(turn_id)

    def update_execution(self, job_id, runtime_ref=None, state=None, **_):
        self.executions[job_id] = state

    def finish_turn(self, turn_id, state, error=None, **_):
        turn = self.turns.get(turn_id)
        if turn and turn.get("state") not in ("SUCCEEDED", "FAILED", "CANCELLED"):
            turn["state"] = state
            turn["error"] = error
        self.finished.append((turn_id, state))


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping PostgreSQL recovery tests")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.db = L.Ledger(DSN)
        L.ensure_test_database(self.db.current_database())
        self.db.init_schema(reset=True)
        from agentone.store import PlatformStore
        from agentone.product import ProductStore
        PlatformStore(self.db).init()
        ProductStore(self.db).init()

    # --------------------------------------------------------------- helpers
    def force_expire(self, job_id):
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET lease_until=now()-interval '1 second' WHERE id=:j",
                    j=job_id)

    def settle(self, job_id):
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET updated_at=now()-interval '30 seconds' WHERE id=:j",
                    j=job_id)

    def recovering_job(self, with_effect=True, kind="job", payload=None):
        payload = payload or {}
        job_id = self.db.enqueue(kind, payload)
        claimed = self.db.claim("w1", lease_seconds=60)
        self.assertEqual(claimed["id"], job_id)
        if with_effect:
            self.db.begin_effect(job_id, "run", worker.request_hash(payload),
                                 "w1", claimed["fence_token"])
        self.force_expire(job_id)
        self.db.expire_leases()
        self.settle(job_id)
        return job_id, self.db.list_recovering()[0]

    # ------------------------------------------------------- orphan scanning
    def test_orphan_scan_uses_exact_lookup_not_batch_limit(self):
        with self.db._tx() as con:
            con.run("""INSERT INTO ledger_jobs(id,tenant,kind,payload,request_hash,state)
                       SELECT 'bulk-'||g,'t','job','{}'::jsonb,'h','SUCCEEDED'
                         FROM generate_series(1,2001) g""")
            con.run("UPDATE ledger_jobs SET state='RUNNING', runtime_ref='ref-a', fence_token=7 WHERE id='bulk-1'")
            con.run("UPDATE ledger_jobs SET release_state='RELEASED', runtime_ref='ref-b', fence_token=7 WHERE id='bulk-2'")

        adapter = FakeAdapter(items=[
            ("bulk-1", "ref-a", 9999, "7"),      # live job: keep
            ("bulk-2", "ref-b", 9999, "7"),      # terminal, released: delete
            ("bulk-2", "ref-c", 9999, "7"),      # wrong ref for the job: keep
            ("bulk-2", "ref-d", 9999, "8"),      # wrong generation: keep
            ("ghost", "ref-z", 9999, None),      # no job record: delete
        ])
        worker.sweep_orphans(self.db, min_age=600,
                             adapter_factory=lambda kind, payload=None: adapter)
        self.assertEqual(set(adapter.deleted), {"ref-b", "ref-z"})

    def test_orphan_scan_db_error_never_deletes(self):
        adapter = FakeAdapter(items=[("bulk-1", "ref-a", 9999, "7")])
        worker.sweep_orphans(BoomLedger(), min_age=600,
                             adapter_factory=lambda kind, payload=None: adapter)
        self.assertEqual(adapter.deleted, [])

    # -------------------------------------------------- completed runtime
    def test_completed_runtime_is_failed_not_re_executed(self):
        job_id, job = self.recovering_job()
        adapter = FakeAdapter(status="completed", found="rt-1")
        worker.reconcile_recovering(self.db, job,
                                    adapter_factory=lambda kind, payload=None: adapter)
        row = self.db.get(job_id)
        self.assertEqual(row["state"], L.FAILED)
        self.assertEqual(row["release_state"], L.RELEASE_RELEASED)
        self.assertEqual(row["attempts"], 1)
        self.assertIn("rt-1", adapter.deleted)

    # ------------------------------------------- unknown creation handling
    def test_unknown_create_does_not_requeue_or_release(self):
        job_id, job = self.recovering_job()
        adapter = FakeAdapter(status="missing", found=None)
        worker.reconcile_recovering(self.db, job,
                                    adapter_factory=lambda kind, payload=None: adapter)
        row = self.db.get(job_id)
        self.assertEqual(row["state"], L.FAILED)
        self.assertNotEqual(row["release_state"], L.RELEASE_RELEASED)
        self.assertEqual(row["attempts"], 1)

        # Release must not claim success while the create outcome is unknown.
        rows = self.db.list_unreleased()
        self.assertTrue(any(r[0] == job_id for r in rows))
        worker.release_unreleased(self.db, [r for r in rows if r[0] == job_id][0],
                                  adapter_factory=lambda kind, payload=None: adapter)
        self.assertNotEqual(self.db.get(job_id)["release_state"], L.RELEASE_RELEASED)

    def test_late_runtime_after_unknown_create_is_reclaimed(self):
        job_id, job = self.recovering_job()
        adapter = FakeAdapter(status="missing", found=None)
        worker.reconcile_recovering(self.db, job,
                                    adapter_factory=lambda kind, payload=None: adapter)
        # The old worker creates the runtime after the recovery decision.
        adapter.found = "late-ref"
        rows = self.db.list_unreleased()
        row = [r for r in rows if r[0] == job_id][0]
        worker.release_unreleased(self.db, row,
                                  adapter_factory=lambda kind, payload=None: adapter)
        self.assertIn("late-ref", adapter.deleted)
        self.assertEqual(self.db.get(job_id)["release_state"], L.RELEASE_RELEASED)
        self.assertEqual(self.db.get(job_id)["attempts"], 1)
        self.assertEqual(self.db.get(job_id)["state"], L.FAILED)

    # ------------------------------------------------------- live adoption
    def _agent_job(self):
        return self.recovering_job(kind="agent_turn",
                                   payload={"kind": "agent_turn",
                                            "turn_id": "turn-1"})

    def _turn(self, state, job_id=None, **extra):
        turn = {"id": "turn-1", "job_id": job_id, "state": state,
                "assistant_message": "", "result": {}, "error": None}
        turn.update(extra)
        return turn

    def test_live_agent_turn_with_finished_turn_is_adopted(self):
        job_id, job = self._agent_job()
        product = FakeProduct({"turn-1": self._turn(
            "SUCCEEDED", job_id=job_id, assistant_message="done",
            result={"ok": True})})
        adapter = FakeAdapter(status="alive", found="rt-1")
        worker.reconcile_recovering(
            self.db, job, adapter_factory=lambda kind, payload=None: adapter,
            product_factory=lambda ledger: product, monitor=False)
        row = self.db.get(job_id)
        self.assertEqual(row["state"], L.SUCCEEDED)
        self.assertEqual(row["release_state"], L.RELEASE_RELEASED)
        self.assertEqual((row["result"] or {}).get("result"), {"ok": True})
        self.assertEqual(row["recovery_resolution"], "adopt")
        self.assertIn("rt-1", adapter.deleted)

    def test_live_agent_turn_cancelled_is_adopted_as_cancelled(self):
        job_id, job = self._agent_job()
        product = FakeProduct({"turn-1": self._turn("CANCELLED", job_id=job_id)})
        adapter = FakeAdapter(status="alive", found="rt-1")
        worker.reconcile_recovering(
            self.db, job, adapter_factory=lambda kind, payload=None: adapter,
            product_factory=lambda ledger: product, monitor=False)
        row = self.db.get(job_id)
        self.assertEqual(row["state"], L.CANCELLED)
        self.assertEqual(row["release_state"], L.RELEASE_RELEASED)
        self.assertIn("rt-1", adapter.deleted)

    def test_live_agent_turn_is_monitored_until_turn_finishes(self):
        job_id, job = self._agent_job()
        turn = self._turn("RUNNING", job_id=job_id)
        product = FakeProduct({"turn-1": turn})
        adapter = FakeAdapter(status="alive", found="rt-1")

        def finish_later():
            time.sleep(1)
            turn.update(state="SUCCEEDED", assistant_message="late done",
                        result={"late": True})

        import threading
        threading.Thread(target=finish_later, daemon=True).start()
        worker.reconcile_recovering(
            self.db, job, adapter_factory=lambda kind, payload=None: adapter,
            product_factory=lambda ledger: product, monitor=True)
        deadline = time.time() + 15
        while time.time() < deadline:
            row = self.db.get(job_id)
            if (row["state"] in (L.SUCCEEDED, L.FAILED, L.CANCELLED)
                    and row["release_state"] == L.RELEASE_RELEASED):
                break
            time.sleep(0.5)
        row = self.db.get(job_id)
        self.assertEqual(row["state"], L.SUCCEEDED)
        self.assertEqual(row["release_state"], L.RELEASE_RELEASED)
        self.assertIn("rt-1", adapter.deleted)

    def test_live_tool_job_is_not_adopted(self):
        job_id, job = self.recovering_job(
            kind="code_tool", payload={"kind": "code_tool"})
        adapter = FakeAdapter(status="alive", found="rt-tool")
        worker.reconcile_recovering(
            self.db, job, adapter_factory=lambda kind, payload=None: adapter,
            product_factory=lambda ledger: FakeProduct(), monitor=False)
        row = self.db.get(job_id)
        self.assertEqual(row["state"], L.FAILED)
        # The fake still reports alive after delete, so reclaim is owed.
        self.assertEqual(row["release_state"], L.RELEASE_PENDING)
        self.assertIn("rt-tool", adapter.deleted)
        adapter.status = "missing"
        rows = [r for r in self.db.list_unreleased() if r[0] == job_id]
        worker.release_unreleased(self.db, rows[0],
                                  adapter_factory=lambda kind, payload=None: adapter)
        self.assertEqual(self.db.get(job_id)["release_state"], L.RELEASE_RELEASED)

    # ------------------------------------------------------- helper pods
    def test_orphan_scan_reclaims_abandoned_helpers(self):
        adapter = FakeAdapter(items=[
            (None, "agentone-files-op-deadbee", 9999, None, "files"),
            (None, "vm-abc-data-reader", 9999, None, "vm-reader"),
            (None, "young-helper", 30, None, "files"),
        ])
        worker.sweep_orphans(self.db, min_age=600,
                             adapter_factory=lambda kind, payload=None: adapter)
        self.assertIn("agentone-files-op-deadbee", adapter.deleted)
        self.assertIn("vm-abc-data-reader", adapter.deleted)
        self.assertNotIn("young-helper", adapter.deleted)

    def test_release_discovery_failure_keeps_responsibility(self):
        job_id = self.db.enqueue("job", {})
        claimed = self.db.claim("w1", lease_seconds=60)
        self.db.complete(job_id, "w1", claimed["fence_token"], {"ok": True})
        # Force the no-ref, pending-release shape.
        with self.db._tx() as con:
            con.run("""UPDATE ledger_jobs SET runtime_ref=NULL, release_state='PENDING'
                        WHERE id=:j""", j=job_id)
        adapter = FakeAdapter(find_error=True)
        worker.release_unreleased(self.db, [job_id, "container", None, "PENDING", None],
                                  adapter_factory=lambda kind, payload=None: adapter)
        self.assertEqual(self.db.get(job_id)["release_state"], L.RELEASE_FAILED)


if __name__ == "__main__":
    unittest.main()


class WorkerPollingTests(unittest.TestCase):
    def test_idle_poll_interval_and_error_backoff_are_independent(self):
        from unittest import mock
        loop = object.__new__(worker.Worker)
        loop.worker_id = "poll-fixture"
        loop.ledger = mock.Mock()
        loop.ledger.claim.return_value = None
        with mock.patch.object(worker.time, "sleep", side_effect=StopIteration) as sleep:
            with self.assertRaises(StopIteration):
                loop.loop()
        sleep.assert_called_once_with(worker.config.CLAIM_IDLE_SECONDS)
        loop.ledger.claim.side_effect = RuntimeError("database unavailable")
        with mock.patch.object(worker.time, "sleep", side_effect=StopIteration) as sleep,                 mock.patch.object(worker.log, "exception"):
            with self.assertRaises(StopIteration):
                loop.loop()
        sleep.assert_called_once_with(2)

    def test_poll_interval_configuration_rejects_invalid_or_nonfinite_values(self):
        from unittest import mock
        for value in ("0", "-1", "nan", "inf", "invalid"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {"AGENTONE_TEST_DELAY": value}):
                self.assertEqual(worker.config._seconds("AGENTONE_TEST_DELAY", 0.2), 0.2)
        with mock.patch.dict(os.environ, {"AGENTONE_TEST_DELAY": "0.125"}):
            self.assertEqual(worker.config._seconds("AGENTONE_TEST_DELAY", 0.2), 0.125)


class CubePoolIdentityTests(unittest.TestCase):
    def test_inspection_is_read_only_and_not_found_is_distinct_from_unknown(self):
        import sys
        from types import SimpleNamespace
        from unittest import mock
        from agentone.runtime import CubeRuntime
        class NotFound(Exception):
            pass
        runtime = object.__new__(CubeRuntime)
        runtime._cfg = object()
        runtime._Sandbox = mock.Mock()
        guest = runtime._Sandbox.return_value
        guest.get_info.return_value = SimpleNamespace(state="paused")
        self.assertEqual(runtime.inspect("guest"), {"status": "alive"})
        runtime._Sandbox.connect.assert_not_called()
        with mock.patch.dict(sys.modules, {"cubesandbox": SimpleNamespace(SandboxNotFoundError=NotFound)}):
            guest.get_info.side_effect = NotFound()
            self.assertEqual(runtime.inspect("guest"), {"status": "missing"})
            guest.get_info.side_effect = TimeoutError()
            self.assertEqual(runtime.inspect("guest"), {"status": "unknown"})

    def test_delete_waits_for_actual_absence(self):
        from unittest import mock
        from agentone.runtime import CubeRuntime
        runtime = object.__new__(CubeRuntime)
        runtime._data_envs = {"guest": {"private": "fixture"}}
        runtime._Sandbox = mock.Mock()
        runtime._cfg = object()
        runtime.inspect = mock.Mock(side_effect=[{"status": "alive"},
                                                {"status": "unknown"},
                                                {"status": "missing"}])
        with mock.patch("agentone.runtime.time.sleep"):
            self.assertTrue(runtime.delete("guest"))
        self.assertEqual(runtime.inspect.call_count, 3)
        self.assertNotIn("guest", runtime._data_envs)

    def test_delete_unknown_keeps_release_obligation_open(self):
        from unittest import mock
        from agentone.runtime import CubeRuntime
        runtime = object.__new__(CubeRuntime)
        runtime._data_envs = {}
        runtime._Sandbox = mock.Mock()
        runtime._cfg = object()
        runtime.inspect = mock.Mock(return_value={"status": "unknown"})
        with mock.patch("agentone.runtime.time.sleep"), self.assertRaises(RuntimeError):
            runtime.delete("guest")

    def test_pool_metadata_and_task_credentials_are_separate(self):
        from unittest import mock
        from agentone.runtime import CubeRuntime
        runtime = object.__new__(CubeRuntime)
        runtime._Sandbox = mock.Mock()
        runtime._Sandbox.create.return_value.sandbox_id = "warm-guest"
        runtime._cfg = object()
        runtime._data_envs = {}
        ref = runtime.create_pool("pool-job", "platform:warm-pool", {"fence": 1})
        metadata = runtime._Sandbox.create.call_args.kwargs["metadata"]
        self.assertEqual(metadata["agentone.pool_job"], "pool-job")
        self.assertNotIn("agentone.job", metadata)
        self.assertEqual(runtime._data_envs[ref], {})
        runtime.bind(ref, {"data_token": "fixture-user-token", "job_id": "actual-job"})
        self.assertEqual(runtime._data_envs[ref]["AGENTONE_DATA_TOKEN"], "fixture-user-token")
        self.assertEqual(runtime._data_envs[ref]["AGENTONE_JOB_ID"], "actual-job")

    def test_pool_resources_are_discoverable_under_their_technical_owner(self):
        from unittest import mock
        from agentone.runtime import CubeRuntime
        runtime = object.__new__(CubeRuntime)
        runtime._Sandbox = mock.Mock()
        runtime._Sandbox.list.return_value = [{
            "sandboxID": "warm-guest",
            "metadata": {"agentone.pool_job": "pool-job", "agentone.fence": "1"},
        }]
        runtime._cfg = object()
        self.assertEqual(runtime.find_by_job("pool-job"), "warm-guest")
        self.assertEqual(runtime.list_managed()[0][:2], ("pool-job", "warm-guest"))


class CubeTemplateGenerationTests(unittest.TestCase):
    def test_request_ids_do_not_change_generation_but_source_changes_do(self):
        import copy
        import sys
        from types import SimpleNamespace
        from unittest import mock
        from agentone.runtime import CubeRuntime
        first = SimpleNamespace(status="READY", template_id="template", version="v2",
            image_info="", job_id="build", cpu_count=0, memory_mb=0,
            create_request={"requestID": "first-call", "volumes": [{"source": "snapshot-a"}]})
        second = copy.deepcopy(first)
        second.create_request["requestID"] = "second-call"
        third = copy.deepcopy(second)
        third.create_request["volumes"][0]["source"] = "snapshot-b"
        template = SimpleNamespace(get=mock.Mock(side_effect=[first, second, third]))
        runtime = object.__new__(CubeRuntime)
        runtime._cfg = object()
        with mock.patch.dict(sys.modules, {"cubesandbox": SimpleNamespace(Template=template)}):
            fingerprints = [runtime.template_fingerprint() for _ in range(3)]
        self.assertEqual(fingerprints[0], fingerprints[1])
        self.assertNotEqual(fingerprints[1], fingerprints[2])
        self.assertEqual(first.create_request["requestID"], "first-call")
