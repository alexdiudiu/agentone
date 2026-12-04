"""P1.1/P1.2 acceptance tests for the PostgreSQL task ledger.

Requires LEDGER_DSN pointing at a **test** database (name must end with
``_test``); the suite refuses to DROP/TRUNCATE anything else. It is skipped
when LEDGER_DSN is unset.

Recovery observations are persisted first and identified by id:
    obs = ledger.record_observation(job, epoch, kind, ref, alive=True)
    ledger.resolve_recovery(job, "adopt", obs, worker="w2")
No resolution can run without such an observation, and an observation from an
older epoch (or for a different runtime) is rejected.
"""

import contextlib
import os
import threading
import time
import unittest
from unittest import mock

from provider import task_ledger as L

DSN = os.environ.get("LEDGER_DSN")


class TestDatabaseGuard(unittest.TestCase):
    def test_rejects_non_test_database(self):
        with self.assertRaises(RuntimeError):
            L.ensure_test_database("agentone")

    def test_accepts_test_database(self):
        self.assertEqual(L.ensure_test_database("ledger_test"), "ledger_test")


class FakeConnection:
    def __init__(self, log, broken=False):
        self.log = log
        self.broken = broken
        self.dead = False
        self.closed = False

    def run(self, sql, **params):
        self.log.append((id(self), sql.split()[0]))
        if self.dead:
            raise RuntimeError("connection is dead")
        if self.broken and sql not in ("SELECT 1", "BEGIN"):
            raise RuntimeError("query failed")
        return []

    def close(self):
        self.closed = True


class PooledTransactionTests(unittest.TestCase):
    def _ledger(self, factory):
        ledger = L.Ledger()
        ledger._new_connection = factory
        return ledger

    def test_sequential_transactions_reuse_one_connection(self):
        created = []

        def factory():
            con = FakeConnection([])
            created.append(con)
            return con
        ledger = self._ledger(factory)
        for _ in range(5):
            with ledger._tx() as con:
                con.run("SELECT 1")
        self.assertEqual(len(created), 1)
        self.assertFalse(created[0].closed)

    def test_failed_transaction_rolls_back_and_is_reused(self):
        created = []

        def factory():
            con = FakeConnection([])
            created.append(con)
            return con
        ledger = self._ledger(factory)
        with self.assertRaises(RuntimeError):
            with ledger._tx() as con:
                con.run("UPDATE x")
                raise RuntimeError("boom")
        self.assertIn("ROLLBACK", [sql for _, sql in created[0].log])
        with ledger._tx() as con:
            con.run("SELECT 1")
        self.assertEqual(len(created), 1)

    def test_dead_pooled_connection_is_replaced(self):
        created = []

        def factory():
            con = FakeConnection([])
            created.append(con)
            return con
        ledger = self._ledger(factory)
        with ledger._tx():
            pass
        created[0].dead = True
        with ledger._tx():
            pass
        self.assertEqual(len(created), 2)
        self.assertTrue(created[0].closed)

    def test_connection_with_broken_begin_is_replaced_once(self):
        created = []

        class BeginBroken(FakeConnection):
            def run(self, sql, **params):
                if sql == "BEGIN":
                    raise RuntimeError("stale")
                return super().run(sql, **params)

        def factory():
            con = BeginBroken([]) if not created else FakeConnection([])
            created.append(con)
            return con
        ledger = self._ledger(factory)
        with ledger._tx() as con:
            con.run("SELECT 1")
        self.assertEqual(len(created), 2)
        self.assertTrue(created[0].closed)

    def test_total_connections_are_capped_and_wait(self):
        created = []

        def factory():
            con = FakeConnection([])
            created.append(con)
            return con
        with mock.patch.object(L, "POOL_MAX_TOTAL", 2), \
                mock.patch.object(L, "POOL_WAIT_SECONDS", 0.05):
            ledger = self._ledger(factory)
            with contextlib.ExitStack() as stack:
                stack.enter_context(ledger._tx())
                stack.enter_context(ledger._tx())
                with self.assertRaisesRegex(L.LedgerError, "pool exhausted"):
                    with ledger._tx():
                        pass
        self.assertEqual(len(created), 2)
        self.assertEqual(len(ledger._live), 2)

    def test_pool_is_bounded_and_closes_excess_connections(self):
        created = []

        def factory():
            con = FakeConnection([])
            created.append(con)
            return con
        ledger = self._ledger(factory)
        with contextlib.ExitStack() as stack:
            for _ in range(L.POOL_MAX_IDLE + 3):
                stack.enter_context(ledger._tx())
        self.assertEqual(len(created), L.POOL_MAX_IDLE + 3)
        self.assertEqual(sum(1 for con in created if con.closed), 3)


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping PostgreSQL ledger tests")
class TaskLedgerTests(unittest.TestCase):
    def setUp(self):
        self.db = L.Ledger(DSN)
        # Code check, not just an environment-variable note.
        L.ensure_test_database(self.db.current_database())
        self.db.init_schema(reset=True)

    def test_pooled_connection_sees_committed_changes(self):
        if not DSN:
            self.skipTest("LEDGER_DSN not set")
        # This suite is ledger-only; do not depend on product tables another
        # test module happens to create.
        with self.db._tx(privileged=True) as con:
            con.run("CREATE TABLE IF NOT EXISTS ledger_pool_probe"
                    "(id TEXT PRIMARY KEY, role TEXT NOT NULL)")
            con.run("INSERT INTO ledger_pool_probe(id,role) VALUES('probe','user') "
                    "ON CONFLICT (id) DO UPDATE SET role='user'")
        for _ in range(2):
            with self.db._tx() as con:
                self.assertEqual(con.run(
                    "SELECT role FROM ledger_pool_probe WHERE id='probe'")[0][0],
                    "user")
        other = L.Ledger(DSN)
        with other._tx() as con:
            con.run("UPDATE ledger_pool_probe SET role='admin' WHERE id='probe'")
        with self.db._tx() as con:
            self.assertEqual(con.run(
                "SELECT role FROM ledger_pool_probe WHERE id='probe'")[0][0],
                "admin")

    # --------------------------------------------------------------- helpers
    def new_job(self, worker="w1", lease=60):
        job_id = self.db.enqueue("job", {})
        claimed = self.db.claim(worker, lease_seconds=lease)
        self.assertEqual(claimed["id"], job_id)
        return job_id, claimed

    def force_expire(self, job_id):
        with self.db._tx() as con:
            con.run(
                "UPDATE ledger_jobs SET lease_until=now()-interval '1 second' WHERE id=:j",
                j=job_id,
            )

    def epoch(self, job_id):
        return self.db.get(job_id)["recovery_epoch"]

    def observe(self, job_id, ref=None, alive=True, kind="cube"):
        return self.db.record_observation(
            job_id, self.epoch(job_id), kind, ref, alive
        )

    # ---------------------------------------------------------- atomic claim
    def test_claim_is_atomic_across_workers(self):
        ids = {self.db.enqueue("job", {"i": i}) for i in range(40)}
        claimed, lock = [], threading.Lock()

        def worker(name):
            db = L.Ledger(DSN)
            while True:
                job = db.claim(name, lease_seconds=60)
                if not job:
                    return
                with lock:
                    claimed.append((job["id"], job["fence_token"]))

        threads = [threading.Thread(target=worker, args=("w%d" % i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(claimed), 40)
        self.assertEqual({c[0] for c in claimed}, ids)
        self.assertTrue(all(fence == 1 for _, fence in claimed))

    def test_enqueue_is_scoped_and_validates_payload(self):
        a = self.db.enqueue("job", {"x": 1}, idempotency_key="k", tenant="t1")
        b = self.db.enqueue("job", {"x": 1}, idempotency_key="k", tenant="t1")
        c = self.db.enqueue("job", {"x": 1}, idempotency_key="k", tenant="t2")
        self.assertEqual(a, b)
        self.assertNotEqual(a, c)
        with self.assertRaises(L.IdempotencyConflict):
            self.db.enqueue("job", {"x": 2}, idempotency_key="k", tenant="t1")

    # ----------------------------------------- expired lease, reaper not run
    def test_expired_lease_blocks_write_before_reaper(self):
        job_id, claimed = self.new_job(lease=60)
        fence = claimed["fence_token"]
        self.force_expire(job_id)

        with self.assertRaises(L.LeaseExpired):
            self.db.complete(job_id, "w1", fence, {"ok": True})
        with self.assertRaises(L.LeaseExpired):
            self.db.heartbeat(job_id, "w1", fence)
        with self.assertRaises(L.LeaseExpired):
            self.db.begin_effect(job_id, "create", "hash", "w1", fence)
        with self.assertRaises(L.LeaseExpired):
            self.db.record_runtime(job_id, "cube", "sb-1", "w1", fence)

        row = self.db.get(job_id)
        self.assertIn(row["state"], (L.CLAIMED, L.RUNNING))
        self.assertEqual(row["fence_token"], fence)

        self.assertEqual(self.db.expire_leases(), [job_id])
        self.assertEqual(self.db.get(job_id)["state"], L.RECOVERING)

    def test_lease_expiry_while_runtime_alive_does_not_requeue(self):
        job_id, claimed = self.new_job()
        self.db.record_runtime(job_id, "cube", "sandbox-1",
                               "w1", claimed["fence_token"])
        self.force_expire(job_id)
        self.assertEqual(self.db.expire_leases(), [job_id])

        self.assertIsNone(self.db.claim("w2", lease_seconds=60))
        with self.assertRaises(L.InvalidState):
            self.db.resolve_recovery(job_id, "adopt", 999999, worker="w2")

        obs_terminate = self.observe(job_id, ref="sandbox-1", alive=True)
        with self.assertRaises(L.InvalidState):
            self.db.resolve_recovery(job_id, "terminate_then_requeue", obs_terminate)

        out = self.db.resolve_recovery(job_id, "adopt", obs_terminate, worker="w2")
        row = self.db.get(job_id)
        self.assertEqual(out["state"], L.RUNNING)
        self.assertEqual(row["owner"], "w2")
        self.assertEqual(row["fence_token"], claimed["fence_token"] + 1)
        self.assertEqual(row["attempts"], 1, "adoption is not a new attempt")

    def test_stale_worker_late_write_is_rejected(self):
        job_id, claimed = self.new_job()
        fence1 = claimed["fence_token"]
        self.force_expire(job_id)
        self.db.expire_leases()

        with self.assertRaises(L.StaleFence):
            self.db.complete(job_id, "w1", fence1, {"ok": True})

        obs = self.observe(job_id, ref=None, alive=False)
        self.db.resolve_recovery(job_id, "terminate_then_requeue", obs)
        job2 = self.db.claim("w2", lease_seconds=60)
        self.assertEqual(job2["id"], job_id)
        self.assertEqual(job2["fence_token"], fence1 + 1)

        with self.assertRaises(L.StaleFence):
            self.db.complete(job_id, "w1", fence1, {"ok": True})
        with self.assertRaises(L.StaleFence):
            self.db.heartbeat(job_id, "w1", fence1, 60)

        self.db.complete(job_id, "w2", job2["fence_token"], {"ok": True})
        self.assertEqual(self.db.get(job_id)["state"], L.SUCCEEDED)

    # ------------------------------------------- effect registration fencing
    def test_two_callers_register_effect_only_one_wins(self):
        job_id, claimed = self.new_job()
        fence = claimed["fence_token"]
        barrier = threading.Barrier(2)
        decisions, lock = [], threading.Lock()

        def caller():
            db = L.Ledger(DSN)
            barrier.wait()
            out = db.begin_effect(job_id, "create-sandbox", "hash-v1", "w1", fence)
            with lock:
                decisions.append(out["decision"])

        threads = [threading.Thread(target=caller) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(decisions.count(L.CALL), 1, decisions)
        self.assertEqual(decisions.count(L.OWNED_DUPLICATE), 1, decisions)
        self.assertEqual(self.db.effect_state(job_id, "create-sandbox")["state"], L.PENDING)

        with self.assertRaises(L.StaleFence):
            self.db.begin_effect(job_id, "other", "h", "w2", fence)

    def test_not_applied_retry_crash_again(self):
        job_id, claimed = self.new_job()
        fence1 = claimed["fence_token"]
        self.assertEqual(
            self.db.begin_effect(job_id, "create", "h1", "w1", fence1)["decision"],
            L.CALL,
        )

        self.force_expire(job_id)
        self.db.expire_leases()
        self.assertEqual(self.db.effect_state(job_id, "create")["state"], L.UNKNOWN)
        self.db.resolve_unknown_effect(job_id, "create", fence1, observed=False)
        obs = self.observe(job_id, ref=None, alive=False)
        self.db.resolve_recovery(job_id, "terminate_then_requeue", obs)

        job2 = self.db.claim("w2", lease_seconds=60)
        fence2 = job2["fence_token"]
        self.assertEqual(
            self.db.begin_effect(job_id, "create", "h1", "w2", fence2)["decision"],
            L.CALL,
        )
        self.assertEqual(self.db.effect_state(job_id, "create")["fence_token"], fence2)

        self.force_expire(job_id)
        self.db.expire_leases()
        self.assertEqual(self.db.effect_state(job_id, "create")["state"], L.UNKNOWN)
        self.db.resolve_unknown_effect(job_id, "create", fence2, observed=False)
        obs = self.observe(job_id, ref=None, alive=False)
        self.db.resolve_recovery(job_id, "terminate_then_requeue", obs)

        job3 = self.db.claim("w3", lease_seconds=60)
        fence3 = job3["fence_token"]
        self.assertEqual(
            self.db.begin_effect(job_id, "create", "h1", "w3", fence3)["decision"],
            L.CALL,
        )
        state = self.db.effect_state(job_id, "create")
        self.assertEqual(state["state"], L.PENDING)
        self.assertEqual(state["fence_token"], fence3)

    def test_unknown_creation_observed_alive_is_adopted(self):
        job_id, claimed = self.new_job()
        fence = claimed["fence_token"]
        self.db.begin_effect(job_id, "create", "h1", "w1", fence)
        self.force_expire(job_id)
        self.db.expire_leases()

        self.assertEqual(
            self.db.resolve_unknown_effect(job_id, "create", fence,
                                           observed=True, response={"ref": "sb-9"}),
            L.CONFIRMED,
        )
        obs = self.observe(job_id, ref="sb-9", alive=True)
        out = self.db.resolve_recovery(job_id, "adopt", obs, worker="w2")
        self.assertEqual(out["state"], L.RUNNING)
        self.assertEqual(self.db.get(job_id)["runtime_ref"], "sb-9")
        self.assertEqual(self.db.get(job_id)["attempts"], 1)

    # -------------------------------------------- recovery observation rules
    def test_unknown_alive_value_is_rejected_and_state_unchanged(self):
        job_id, _ = self.new_job()
        self.force_expire(job_id)
        self.db.expire_leases()
        before = self.db.get(job_id)

        with self.assertRaises(L.InvalidState):
            self.db.record_observation(job_id, self.epoch(job_id), "cube", "sb-1", None)

        after = self.db.get(job_id)
        self.assertEqual(before["state"], after["state"])
        self.assertEqual(before["runtime_state"], after["runtime_state"])

    def test_observation_cannot_override_recorded_runtime(self):
        job_id, claimed = self.new_job()
        self.db.record_runtime(job_id, "cube", "sb-a", "w1", claimed["fence_token"])
        self.force_expire(job_id)
        self.db.expire_leases()

        self.observe(job_id, ref="sb-a", alive=True)
        with self.assertRaises(L.StaleObservation):
            self.observe(job_id, ref="sb-b", alive=True)

    def test_resolution_requires_a_persisted_observation(self):
        job_id, _ = self.new_job()
        self.force_expire(job_id)
        self.db.expire_leases()

        with self.assertRaises(L.InvalidState):
            self.db.resolve_recovery(job_id, "adopt", 424242, worker="w2")
        with self.assertRaises(L.InvalidState):
            self.db.resolve_recovery(job_id, "terminate_then_requeue", 424242)
        self.assertEqual(self.db.get(job_id)["state"], L.RECOVERING)

    def test_old_observation_rejected_in_new_recovery_epoch(self):
        job_id, _ = self.new_job()
        self.force_expire(job_id)
        self.db.expire_leases()
        obs1 = self.observe(job_id, ref="sb-1", alive=True)
        self.db.resolve_recovery(job_id, "adopt", obs1, worker="w2", lease_seconds=0)

        self.force_expire(job_id)
        self.db.expire_leases()
        epoch2 = self.epoch(job_id)

        with self.assertRaises(L.StaleObservation):
            self.db.resolve_recovery(job_id, "adopt", obs1, worker="w3")
        with self.assertRaises(L.StaleObservation):
            self.db.record_observation(job_id, epoch2 - 1, "cube", "sb-1", True)

        obs2 = self.observe(job_id, ref="sb-1", alive=True)
        self.assertEqual(
            self.db.resolve_recovery(job_id, "adopt", obs2, worker="w3")["state"],
            L.RUNNING,
        )

    def test_unknown_runtime_observation_cannot_be_read_as_terminated(self):
        job_id, _ = self.new_job()
        self.force_expire(job_id)
        self.db.expire_leases()
        obs = self.db.record_unknown_observation(job_id, self.epoch(job_id), "sb-1")
        self.assertNotEqual(self.db.get(job_id)["runtime_state"], "terminated")
        with self.assertRaises(L.InvalidState):
            self.db.resolve_recovery(job_id, "terminate_then_requeue", obs)
        with self.assertRaises(L.InvalidState):
            self.db.resolve_recovery(job_id, "adopt", obs, worker="w2")

    # --------------------------------------------- success vs. release
    def test_fail_with_live_runtime_keeps_reclaim(self):
        job_id, claimed = self.new_job()
        self.db.record_runtime(job_id, "cube", "sb-1", "w1", claimed["fence_token"])
        self.force_expire(job_id)
        self.db.expire_leases()
        obs = self.observe(job_id, ref="sb-1", alive=True)
        out = self.db.resolve_recovery(job_id, "fail", obs)
        self.assertEqual(out["release_state"], L.RELEASE_PENDING)
        self.assertIn(job_id, [r[0] for r in self.db.list_unreleased()])

    def test_fail_with_unknown_runtime_keeps_reclaim(self):
        job_id, _ = self.new_job()
        self.force_expire(job_id)
        self.db.expire_leases()
        obs = self.db.record_unknown_observation(job_id, self.epoch(job_id), None)
        out = self.db.resolve_recovery(job_id, "fail", obs)
        self.assertEqual(out["release_state"], L.RELEASE_PENDING)
        self.assertIn(job_id, [r[0] for r in self.db.list_unreleased()])

    def test_success_does_not_claim_terminated_and_failed_release_is_kept(self):
        job_id, claimed = self.new_job()
        fence = claimed["fence_token"]
        self.db.record_runtime(job_id, "cube", "sb-1", "w1", fence)
        self.db.complete(job_id, "w1", fence, {"ok": True})

        row = self.db.get(job_id)
        self.assertEqual(row["state"], L.SUCCEEDED)
        self.assertNotEqual(row["runtime_state"], "terminated")
        self.assertEqual(row["release_state"], L.RELEASE_PENDING)

        self.db.release_failed(job_id, "rgw timeout")
        row = self.db.get(job_id)
        self.assertEqual(row["release_state"], L.RELEASE_FAILED)
        self.assertNotEqual(row["runtime_state"], "terminated")
        self.assertIn(job_id, [r[0] for r in self.db.list_unreleased()])

        self.db.release_succeeded(job_id, runtime_ref="sb-1")
        row = self.db.get(job_id)
        self.assertEqual(row["release_state"], L.RELEASE_RELEASED)
        self.assertEqual(row["runtime_state"], "terminated")
        self.assertEqual(self.db.list_unreleased(), [])


if __name__ == "__main__":
    unittest.main()
