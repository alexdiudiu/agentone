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
    def get(self, job_id):
        raise RuntimeError("db down")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping PostgreSQL recovery tests")
class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.db = L.Ledger(DSN)
        L.ensure_test_database(self.db.current_database())
        self.db.init_schema(reset=True)

    # --------------------------------------------------------------- helpers
    def force_expire(self, job_id):
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET lease_until=now()-interval '1 second' WHERE id=:j",
                    j=job_id)

    def settle(self, job_id):
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET updated_at=now()-interval '30 seconds' WHERE id=:j",
                    j=job_id)

    def recovering_job(self, with_effect=True):
        job_id = self.db.enqueue("job", {})
        claimed = self.db.claim("w1", lease_seconds=60)
        self.assertEqual(claimed["id"], job_id)
        if with_effect:
            self.db.begin_effect(job_id, "run", worker.request_hash({}),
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
