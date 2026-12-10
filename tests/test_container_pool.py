"""Container pool entry lifecycle and token checks."""

import os
import unittest
from unittest import mock

from agentone import config, container_pool, pool_runner

DSN = os.environ.get("LEDGER_DSN")


class PoolRunnerEnvTests(unittest.TestCase):
    def test_task_env_whitelists_and_never_leaks_manager_secrets(self):
        with mock.patch.dict(os.environ, {
                "AGENTONE_POOL_TOKEN": "manager-secret",
                "AGENTONE_API_URL": "http://api",
                "POD_NAME": "pool-pod",
                "PATH": "/bin", "HOME": "/tmp", "CUSTOM": "x"}):
            env = pool_runner.task_env({"AGENTONE_DATA_TOKEN": "task-token"})
        for leaked in ("AGENTONE_POOL_TOKEN", "AGENTONE_API_URL", "POD_NAME",
                       "CUSTOM"):
            self.assertNotIn(leaked, env)
        self.assertEqual(env["PATH"], "/bin")
        self.assertEqual(env["AGENTONE_DATA_TOKEN"], "task-token")


class PoolTokenTests(unittest.TestCase):
    def test_token_and_enable_flags(self):
        with mock.patch.object(config, "CONTAINER_POOL_TOKEN", "secret"), \
                mock.patch.object(config, "CONTAINER_POOL_TARGET", 1):
            self.assertTrue(container_pool.enabled())
            self.assertTrue(container_pool.authorize("secret"))
            with self.assertRaises(container_pool.PoolError):
                container_pool.authorize("other")
            with self.assertRaises(container_pool.PoolError):
                container_pool.authorize("")
        with mock.patch.object(config, "CONTAINER_POOL_TOKEN", ""), \
                mock.patch.object(config, "CONTAINER_POOL_TARGET", 0):
            self.assertFalse(container_pool.enabled())
            with self.assertRaises(container_pool.PoolError):
                container_pool.authorize("x")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping container pool PostgreSQL tests")
class ContainerPoolPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from provider import task_ledger as L
        from agentone.store import PlatformStore
        from agentone.product import ProductStore
        cls.L = L
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        PlatformStore(cls.db).init()
        ProductStore(cls.db).init()
        cls.pool = container_pool.ContainerPool(cls.db)
        cls.pool.init()

    def setUp(self):
        with self.db._tx() as con:
            con.run("DELETE FROM container_pool_entries")
            con.run("INSERT INTO platform_users(id,username,token_hash,role) "
                    "VALUES('u1','u1','h1','user') ON CONFLICT (id) DO NOTHING")

    def _job(self):
        job_id = self.db.enqueue("agent_turn", {"kind": "agent_turn"}, tenant="u1")
        claimed = self.db.claim("w1", lease_seconds=60)
        self.db.start(job_id, "w1", claimed["fence_token"])
        return job_id, claimed["fence_token"]

    def test_register_assign_deliver_and_done(self):
        self.pool.register("pool-pod-1", "10.0.0.1")
        self.assertEqual(self.pool.ready_count(), 1)
        job_id, fence = self._job()
        assigned = self.pool.assign(job_id, "w1", fence)
        self.assertEqual(assigned["pod"], "pool-pod-1")
        self.assertEqual(self.pool.ready_count(), 0)
        self.assertIsNone(self.pool.assign(job_id, "w1", fence))
        first = self.pool.assignment("pool-pod-1")
        self.assertEqual(first["job_id"], job_id)
        self.pool.done("pool-pod-1", job_id)
        self.assertEqual(self.pool.ready_count(), 1)
        self.assertIsNone(self.pool.assignment("pool-pod-1"))
        with self.db._tx() as con:
            ref = con.run("SELECT runtime_ref FROM ledger_jobs WHERE id=:j",
                          j=job_id)[0][0]
        self.assertEqual(ref, "pool-pod-1")

    def test_done_requires_matching_claim_and_expiry_retires(self):
        self.pool.register("pool-pod-2")
        job_id, fence = self._job()
        self.pool.assign(job_id, "w1", fence)
        with self.assertRaises(container_pool.PoolError):
            self.pool.done("pool-pod-2", "other-job")
        self.pool.done("pool-pod-2", job_id)
        with self.db._tx() as con:
            con.run("""UPDATE container_pool_entries
                          SET expires_at=now()-interval '1 minute'
                        WHERE pod_name='pool-pod-2'""")
        self.assertEqual(self.pool.expire(), 1)
        self.assertEqual(self.pool.ready_count(), 0)
        self.assertTrue(self.pool.assignment("pool-pod-2")["retire"])

    def test_register_rejects_claimed_pod(self):
        self.pool.register("pool-pod-3")
        job_id, fence = self._job()
        self.pool.assign(job_id, "w1", fence)
        with self.assertRaises(container_pool.PoolError):
            self.pool.register("pool-pod-3")

    def test_register_and_assign_share_profile_contract(self):
        """v64.4 F06: a pod registered with profile 'large' is claimed only by
        an assign matching that profile; the default pool is unaffected."""
        self.pool.register("pool-large-1", "10.0.0.5", profile="large")
        self.assertEqual(self.pool.ready_count(profile="large"), 1)
        self.assertEqual(self.pool.ready_count(), 0)
        # Pool for the 'large' profile is claimed by a 'large' turn.
        job, fence = self._job()
        assigned = self.pool.assign(job, "w1", fence, profile="large")
        self.assertEqual(assigned["pod"], "pool-large-1")
        # Register another default pod and check default assign is unaffected
        # by the large-profile entry.
        self.pool.register("pool-default-1", "10.0.0.6")
        job2, fence2 = self._job()
        assigned2 = self.pool.assign(job2, "w1", fence2, profile="default")
        self.assertEqual(assigned2["pod"], "pool-default-1")
        # The large pod cannot be claimed by a default assign.
        job3, fence3 = self._job()
        self.assertIsNone(self.pool.assign(job3, "w1", fence3, profile="default"))


if __name__ == "__main__":
    unittest.main()
