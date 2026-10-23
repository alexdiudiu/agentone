import concurrent.futures
import json
import tempfile
import time
import unittest
from pathlib import Path

from provider.adapter import safe_path
from provider.db import Conflict, Store
from provider.worker import Worker

REQUEST = {"task_kind": "csv_summary", "runtime_kind": "container", "product_execution_ref": "",
           "timeout_seconds": 300, "startup_delay_seconds": 0}


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.init()
        self.store.seed_users({"user-a": {"token": "a" * 40, "role": "user"},
                               "user-b": {"token": "b" * 40, "role": "user"}})

    def tearDown(self):
        self.tmp.cleanup()

    def submit(self, key="test", request=None):
        return self.store.submit("user-a", request or REQUEST, key)

    def test_concurrent_idempotency_and_conflict(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            ids = list(pool.map(lambda _: self.submit(), range(16)))
        self.assertEqual(len(set(ids)), 1)
        with self.assertRaises(Conflict):
            self.submit(request={**REQUEST, "timeout_seconds": 1})
        other = self.store.submit("user-b", REQUEST, "test")
        self.assertNotEqual(other, ids[0])

    def test_admission_and_cleanup_failure_hold_capacity(self):
        eid = self.submit()
        self.submit("second")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: self.store.admit(), range(4)))
        self.assertEqual(sum(x is not None for x in claims), 1)
        lease = next(x[1] for x in claims if x)

        class Broken:
            def destroy(self, _):
                raise RuntimeError("controlled adapter failure")

        worker = Worker(self.store, Broken())
        with self.assertLogs("provider.worker", level="ERROR"):
            self.assertFalse(worker.release(lease, "TEST"))
        self.assertEqual(self.store.query("SELECT state FROM runtime_leases")[0]["state"], "CLEANUP_FAILED")
        self.assertIsNone(self.store.admit())

        class Recovered:
            def destroy(self, _):
                pass

        worker.adapter = Recovered()
        self.assertTrue(worker.release(lease, "RETRY"))
        self.assertIsNotNone(self.store.admit())

    def test_queue_cancel_never_allocates_and_terminal_is_immutable(self):
        eid = self.submit()
        self.store.cancel(eid)
        self.assertIsNone(self.store.admit())
        self.store.transition(eid, "SUCCEEDED")
        self.assertEqual(self.store.query("SELECT state FROM infra_executions")[0]["state"], "CANCELED")

    def test_running_cancel_wins_over_uncommitted_success(self):
        eid = self.submit()
        self.store.admit()
        self.store.cancel(eid)
        self.store.transition(eid, "SUCCEEDED")
        self.assertEqual(self.store.query("SELECT state FROM infra_executions")[0]["state"], "CANCELED")

    def test_plan_is_pinned_and_cleanup_retry_does_not_overwrite_completed_job(self):
        eid = self.submit()
        _, lease = self.store.admit()
        self.store.job(eid, "SUCCEEDED", 0, "completed output")
        self.store.transition(eid, "SUCCEEDED")
        self.store.set_lease(lease["id"], "CLEANUP_FAILED", reason="COMPLETED", error="controlled")

        class Recovered:
            def destroy(self, _):
                pass

        Worker(self.store, Recovered()).recover()
        job = self.store.query("SELECT * FROM runtime_jobs")[0]
        self.assertEqual(job["state"], "SUCCEEDED")
        self.assertEqual(job["log"], "completed output")
        saved = json.loads(self.store.query("SELECT request_json FROM infra_executions")[0]["request_json"])
        self.assertIn("sha256:", saved["_plan"]["image"])
        self.assertEqual(saved["_plan"]["memory_mb"], 512)

    def test_expired_lease_aborts_job_and_releases_capacity(self):
        eid = self.submit()
        row, lease = self.store.admit()
        lease["expires_at"] = time.time() - 1

        class Container:
            id = "test-instance"

            def start(self):
                pass

        class Fake:
            def create(self, _):
                return Container()

            def put_file(self, *args):
                pass

            def start_job(self, *args):
                return "test-job"

            def destroy(self, _):
                pass

        workload = Path(__file__).resolve().parents[1] / "validation/p0/workload"
        # 远程测试镜像的共同任务位于 /app/provider/workload。
        if not workload.exists():
            workload = Path("/app/provider/workload")
        Worker(self.store, Fake(), workload).run_one(row, lease)
        state = self.store.query("SELECT state,error FROM infra_executions")[0]
        self.assertEqual(state["error"], "LEASE_EXPIRED")
        self.assertEqual(self.store.query("SELECT state FROM runtime_jobs")[0]["state"], "TIMED_OUT")
        self.assertEqual(self.store.query("SELECT state FROM runtime_leases")[0]["state"], "RELEASED")

    def test_restart_reconciliation_preserves_ledger(self):
        eid = self.submit()
        self.store.admit()

        class Fake:
            def destroy(self, lease):
                self.deleted = lease["instance_name"]

        adapter = Fake()
        Worker(Store(self.tmp.name), adapter).recover()
        execution = self.store.query("SELECT * FROM infra_executions")[0]
        self.assertEqual(execution["error"], "WORKER_RESTARTED")
        self.assertEqual(self.store.query("SELECT state FROM runtime_leases")[0]["state"], "RELEASED")
        self.assertIn(eid, adapter.deleted)

    def test_reject_ambiguous_and_escaping_paths(self):
        for path in ("../secret", "/etc/passwd", "foo/../secret", "./foo", "a//b", "a\\b", "x\x00"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                safe_path(path)
        self.assertEqual(safe_path("results/report.md"), "/workspace/results/report.md")


if __name__ == "__main__":
    unittest.main()
