"""v72.3 tenant fair scheduling integration tests (dedicated *_test DB)."""
import os
import threading
import time
import unittest
import uuid
from unittest import mock

import provider.task_ledger as L
from agentone import config, container_pool, tenant_scheduler, warm_pool, worker
from agentone.product import ProductStore
from agentone.store import PlatformStore, token_hash

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping tenant scheduler tests")
class TenantSchedulerPGTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agentone.capabilities import CapabilityStore
        from agentone.policy import PolicyStore
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()
        cls.policy = PolicyStore(cls.db)
        cls.policy.init()
        cls.caps = CapabilityStore(cls.db)
        cls.caps.init()
        container_pool.ContainerPool(cls.db).init()
        tenant_scheduler.init_schema(cls.db)

    def setUp(self):
        with self.db._tx(privileged=True) as con:
            for table in (
                    "container_pool_entries", "runtime_pool_entries",
                    "pool_targets", "cube_pool_targets",
                    "tenant_dispatch_state", "tenant_quotas",
                    "tool_approvals", "agent_tool_calls", "agent_steps",
                    "agent_execution_events", "workspace_artifacts",
                    "workspace_staging", "session_file_versions",
                    "session_files", "agent_executions", "agent_turns",
                    "agent_sessions", "session_stores",
                    "agent_service_revisions", "agent_identities",
                    "release_tickets", "agent_deployments",
                    "agent_publications", "agent_versions", "agent_drafts",
                    "platform_agents",
                    "ledger_observations", "ledger_events",
                    "ledger_effects", "ledger_jobs"):
                con.run("DELETE FROM %s" % table)
        self.addCleanup(self._clear_quotas)

    def _clear_quotas(self):
        with self.db._tx(privileged=True) as con:
            con.run("DELETE FROM tenant_quotas")
            con.run("DELETE FROM tenant_dispatch_state")

    def set_quota(self, tenant_id, inflight_limit):
        with self.db._tx(privileged=True) as con:
            con.run(
                """INSERT INTO tenant_quotas(tenant_id,inflight_limit,updated_at)
                   VALUES(:t,:i,now())
                   ON CONFLICT (tenant_id) DO UPDATE SET
                     inflight_limit=EXCLUDED.inflight_limit, updated_at=now()""",
                t=tenant_id, i=inflight_limit)

    def enqueue(self, tenant_id, payload=None, kind="agent_turn",
                tenant_user="u-test", lag=0):
        payload = payload or {"kind": "agent_turn", "runtime_kind": "container"}
        with L.tenant_context(tenant_id):
            job_id = self.db.enqueue(kind, payload, tenant=tenant_user)
        if lag:
            with self.db._tx(privileged=True) as con:
                con.run(
                    """UPDATE ledger_jobs
                          SET created_at=now()-make_interval(secs => :s)
                        WHERE id=:j""", s=int(lag), j=job_id)
        return job_id

    def direct_start(self, job_id, tenant_id, owner, fence=None):
        claimed = self.db.claim(owner, lease_seconds=60, job_id=job_id,
                                across_tenants=True)
        self.assertIsNotNone(claimed)
        with L.tenant_context(tenant_id):
            self.db.start(job_id, owner, claimed["fence_token"])
        return claimed["fence_token"]

    def finish(self, job_id, tenant_id, owner, fence, runtime_ref=None):
        with L.tenant_context(tenant_id):
            if runtime_ref:
                self.db.record_runtime(job_id, "container", runtime_ref,
                                       owner, fence)
            self.assertTrue(self.db.complete(job_id, owner, fence, {"ok": True}))
            if runtime_ref:
                self.assertTrue(self.db.release_succeeded(
                    job_id, runtime_ref=runtime_ref))

    def test_claim_fair_enforces_limit_and_skips_to_low_tenant(self):
        a, b = "tenant-v723-a", "tenant-v723-b"
        self.set_quota(a, 1)
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            a1 = self.enqueue(a, lag=100)
            a2 = self.enqueue(a, lag=90)
            b1 = self.enqueue(b, lag=80)
            first = tenant_scheduler.claim_fair(self.db, "w1", 60)
            second = tenant_scheduler.claim_fair(self.db, "w2", 60)
            third = tenant_scheduler.claim_fair(self.db, "w3", 60)
            self.assertEqual(first["id"], a1)
            self.assertEqual(second["id"], b1)
            self.assertIsNone(third)
            self.assertEqual(tenant_scheduler.capacity_snapshot(self.db, a)["active"], 1)
            self.assertEqual(tenant_scheduler.capacity_snapshot(self.db, b)["active"], 1)
            self.finish(a1, a, "w1", first["fence_token"], "ref-a1")
            fourth = tenant_scheduler.claim_fair(self.db, "w4", 60)
            self.assertEqual(fourth["id"], a2)
            with self.db._tx(privileged=True) as con:
                events = con.run(
                    """SELECT detail FROM ledger_events
                        WHERE job_id=:j AND event='tenant_scheduled'""",
                    j=first["id"])
            self.assertTrue(events)
            detail = json_load(events[0][0])
            self.assertEqual(detail["tenant_id"], a)
            self.assertEqual(detail["limit"], 1)

    def test_fair_lru_and_intra_tenant_fifo(self):
        high, low = "tenant-v723-high", "tenant-v723-low"
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            h1 = self.enqueue(high, lag=100)
            first = tenant_scheduler.claim_fair(self.db, "w1", 60)
            self.assertEqual(first["id"], h1)
            self.finish(h1, high, "w1", first["fence_token"], "ref-h1")
            # High has older backlog; low is newer but was never dispatched.
            h2 = self.enqueue(high, lag=90)
            l1 = self.enqueue(low, lag=80)
            second = tenant_scheduler.claim_fair(self.db, "w2", 60)
            self.assertEqual(second["id"], l1)
            # Now low holds the only active slot; high qualifies with fewer
            # active slots and keeps its own FIFO (h2 before later high jobs).
            h3 = self.enqueue(high, lag=70)
            third = tenant_scheduler.claim_fair(self.db, "w3", 60)
            self.assertEqual(third["id"], h2)

    def test_low_tenant_wins_when_high_is_below_limit_but_holding_slot(self):
        high, low = "tenant-v723-h2", "tenant-v723-l2"
        self.set_quota(high, 2)
        self.set_quota(low, 2)
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            h1 = self.enqueue(high, lag=100)
            h2 = self.enqueue(high, lag=90)
            first = tenant_scheduler.claim_fair(self.db, "w1", 60)
            self.assertEqual(first["id"], h1)
            l1 = self.enqueue(low, lag=80)
            # High is below its limit (1 < 2) and has an older backlog job,
            # yet low has fewer active slots and must get the free slot.
            second = tenant_scheduler.claim_fair(self.db, "w2", 60)
            self.assertEqual(second["id"], l1)

    def test_capacity_holds_release_pending_and_recovering_adoption(self):
        a = "tenant-v723-release"
        self.set_quota(a, 1)
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            j1 = self.enqueue(a, lag=10)
            claimed = tenant_scheduler.claim_fair(self.db, "w1", 60)
            self.assertEqual(claimed["id"], j1)
            fence = claimed["fence_token"]
            with L.tenant_context(a):
                self.db.record_runtime(j1, "container", "ref-j1", "w1", fence)
                self.assertTrue(self.db.complete(j1, "w1", fence, {}))
            self.assertEqual(self.db.get_privileged(j1)["release_state"], "PENDING")
            j2 = self.enqueue(a, lag=5)
            self.assertIsNone(tenant_scheduler.claim_fair(self.db, "w2", 60))
            with L.tenant_context(a):
                self.assertTrue(self.db.release_succeeded(j1, runtime_ref="ref-j1"))
            nxt = tenant_scheduler.claim_fair(self.db, "w2", 60)
            self.assertEqual(nxt["id"], j2)

        # Adopted RECOVERING runtime keeps counting as one active slot.
        b = "tenant-v723-adopt"
        self.set_quota(b, 1)
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            b1 = self.enqueue(b, lag=10)
            c1 = tenant_scheduler.claim_fair(self.db, "wb1", 60)
            self.assertEqual(c1["id"], b1)
            fence = c1["fence_token"]
            with L.tenant_context(b):
                self.db.record_runtime(b1, "container", "ref-b1", "wb1", fence)
            with self.db._tx(privileged=True) as con:
                con.run(
                    """UPDATE ledger_jobs SET lease_until=now()-interval '1 second'
                        WHERE id=:j""", j=b1)
            with L.tenant_context(b):
                self.db.expire_leases()
            row = self.db.get_privileged(b1)
            self.assertEqual(row["state"], "RECOVERING")
            b2 = self.enqueue(b, lag=5)
            self.assertIsNone(tenant_scheduler.claim_fair(self.db, "wb2", 60))
            with L.tenant_context(b):
                obs = self.db.record_observation(
                    b1, row["recovery_epoch"], "container", "ref-b1", True)
                adopted = self.db.resolve_recovery(
                    b1, "adopt", obs, worker="reconciler-test")
            self.assertEqual(adopted["fence_token"], fence + 1)
            self.assertEqual(tenant_scheduler.capacity_snapshot(self.db, b)["active"], 1)
            self.assertIsNone(tenant_scheduler.claim_fair(self.db, "wb3", 60))
            with L.tenant_context(b):
                self.assertTrue(self.db.complete(
                    b1, "reconciler-test", adopted["fence_token"], {}))
                self.assertTrue(self.db.release_succeeded(
                    b1, runtime_ref="ref-b1"))
            after = tenant_scheduler.claim_fair(self.db, "wb3", 60)
            self.assertEqual(after["id"], b2)

        # Requeued retry frees its old slot and cannot double-run the retry.
        c = "tenant-v723-retry"
        self.set_quota(c, 1)
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            r1 = self.enqueue(c, lag=10)
            c1 = tenant_scheduler.claim_fair(self.db, "wr1", 60)
            with self.db._tx(privileged=True) as con:
                con.run(
                    """UPDATE ledger_jobs SET lease_until=now()-interval '1 second'
                        WHERE id=:j""", j=r1)
            with L.tenant_context(c):
                self.db.expire_leases()
            recovering = self.db.get_privileged(r1)
            self.assertEqual(recovering["state"], "RECOVERING")
            r2 = self.enqueue(c, lag=5)
            self.assertIsNone(tenant_scheduler.claim_fair(self.db, "wr2", 60))
            with L.tenant_context(c):
                obs = self.db.record_observation(
                    r1, recovering["recovery_epoch"], "container", None, False)
                self.db.resolve_recovery(r1, "terminate_then_requeue", obs)
            retried = tenant_scheduler.claim_fair(self.db, "wr2", 60)
            self.assertEqual(retried["id"], r1)
            self.assertIsNone(tenant_scheduler.claim_fair(self.db, "wr3", 60))

    def test_concurrent_claim_fair_never_exceeds_limit(self):
        a = "tenant-v723-race"
        self.set_quota(a, 1)
        jobs = [self.enqueue(a, lag=100 - i) for i in range(6)]
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            barrier = threading.Barrier(6)
            claimed, errors = [], []

            def take(index):
                try:
                    ledger = L.Ledger(DSN)
                    barrier.wait(timeout=10)
                    job = tenant_scheduler.claim_fair(
                        ledger, "race-%d" % index, 60)
                    if job:
                        claimed.append(job)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=take, args=(i,))
                       for i in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)
                self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(len(claimed), 1)
            self.assertEqual(claimed[0]["id"], jobs[0])
            snapshot = tenant_scheduler.capacity_snapshot(self.db, a)
            self.assertEqual(snapshot["active"], 1)
            self.finish(claimed[0]["id"], a, claimed[0]["owner"],
                        claimed[0]["fence_token"], "ref-race")
            nxt = tenant_scheduler.claim_fair(self.db, "race-next", 60)
            self.assertEqual(nxt["id"], jobs[1])

    def test_handle_defers_over_limit_before_pool_or_cold_allocation(self):
        a = "tenant-v723-handle"
        self.set_quota(a, 1)
        payload1 = {"kind": "agent_turn", "runtime_kind": "container",
                    "turn_id": "turn-a1"}
        payload2 = {"kind": "agent_turn", "runtime_kind": "cube",
                    "turn_id": "turn-a2"}
        j1 = self.enqueue(a, payload1, lag=10)
        j2 = self.enqueue(a, payload2, lag=5)
        g1 = self.db.claim("w1", 60, job_id=j1, across_tenants=True)
        g2 = self.db.claim("w2", 60, job_id=j2, across_tenants=True)
        with L.tenant_context(a):
            self.db.start(j1, "w1", g1["fence_token"])
            self.db.start(j2, "w2", g2["fence_token"])
        self.assertEqual(tenant_scheduler.capacity_snapshot(self.db, a)["active"], 2)
        handler = object.__new__(worker.Worker)
        handler.ledger, handler.worker_id = self.db, "w2"
        handler.product = None
        handler.handle(g2)
        row = self.db.get_privileged(j2)
        self.assertEqual(row["state"], "QUEUED")
        self.assertIsNone(row["owner"])
        self.assertIsNone(row["runtime_ref"])
        with self.db._tx(privileged=True) as con:
            self.assertEqual(con.run(
                "SELECT count(*) FROM ledger_effects WHERE job_id=:j", j=j2)[0][0], 0)
            deferred = con.run(
                """SELECT detail FROM ledger_events
                    WHERE job_id=:j AND event='tenant_deferred'""", j=j2)
        self.assertEqual(len(deferred), 1)
        self.finish(j1, a, "w1", g1["fence_token"])
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            nxt = tenant_scheduler.claim_fair(self.db, "w3", 60)
        self.assertEqual(nxt["id"], j2)

    def test_pool_assign_and_cube_claim_respect_limit(self):
        a = "tenant-v723-pool"
        self.set_quota(a, 1)
        with mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            # Container pool path.
            pool = container_pool.ContainerPool(self.db)
            pool.init()
            reg = pool.register("v723-pool-pod-1", "", profile="default")
            self.assertTrue(reg["runner_id"])
            j1 = self.enqueue(a, {"kind": "agent_turn",
                                  "runtime_kind": "container"}, lag=10)
            j2 = self.enqueue(a, {"kind": "agent_turn",
                                  "runtime_kind": "container"}, lag=5)
            f1 = self.direct_start(j1, a, "w1")
            g2 = self.db.claim("w2", 60, job_id=j2, across_tenants=True)
            f2 = g2["fence_token"]
            with L.tenant_context(a):
                self.db.start(j2, "w2", f2)
            self.assertIsNone(pool.assign(j2, "w2", f2, profile="default"))
            with self.db._tx(privileged=True) as con:
                self.assertEqual(con.run(
                    "SELECT state FROM container_pool_entries WHERE pod_name=:p",
                    p="v723-pool-pod-1")[0][0], "READY")
            self.assertIsNone(self.db.get_privileged(j2)["runtime_ref"])
            self.finish(j1, a, "w1", f1)
            assigned = pool.assign(j2, "w2", f2, profile="default")
            self.assertEqual(assigned["pod"], "v723-pool-pod-1")
            self.assertEqual(self.db.get_privileged(j2)["runtime_ref"],
                             "v723-pool-pod-1")

            # Cube pool path.
            b = "tenant-v723-cube"
            self.set_quota(b, 1)
            adapter = mock.Mock()
            adapter.template_fingerprint.return_value = "fixture-template"
            adapter.create_pool.return_value = "cube-pool-ref"
            adapter.run.return_value = {"exit_code": 0}
            manager = warm_pool.CubePoolManager(
                self.db, lambda kind, payload: adapter)
            with mock.patch.object(config, "CUBE_WARM_POOL_TARGET", 1), \
                    mock.patch.object(config, "CUBE_POOL_TEMPLATE_FINGERPRINT",
                                      "fixture-template"):
                reserved = manager._reserve()
                manager._populate(reserved)
                c1 = self.enqueue(b, {"kind": "agent_turn",
                                      "runtime_kind": "cube"}, lag=10)
                c2 = self.enqueue(b, {"kind": "agent_turn",
                                      "runtime_kind": "cube"}, lag=5)
                cf1 = self.direct_start(c1, b, "wc1")
                cg2 = self.db.claim("wc2", 60, job_id=c2, across_tenants=True)
                cf2 = cg2["fence_token"]
                with L.tenant_context(b):
                    self.db.start(c2, "wc2", cf2)
                self.assertIsNone(warm_pool.claim(
                    self.db, c2, "wc2", cf2))
                with self.db._tx(privileged=True) as con:
                    self.assertEqual(con.run(
                        "SELECT state FROM runtime_pool_entries WHERE runtime_ref=:r",
                        r="cube-pool-ref")[0][0], "READY")
                self.finish(c1, b, "wc1", cf1)
                ref = warm_pool.claim(self.db, c2, "wc2", cf2)
                self.assertEqual(ref, "cube-pool-ref")

    def test_admission_decision_uses_effective_tenant_limit(self):
        x = uuid.uuid4().hex[:8]
        owner = self.store.create_user("v723-adm-" + x, token_hash("a" + x),
                                       "user")
        agent = "a-" + x
        version = "v-" + x
        pub = "p-" + x
        dep = "d-" + x
        with self.db._tx() as con:
            con.run("""INSERT INTO platform_agents(id,user_id,name,runtime_kind,spec)
                       VALUES(:a,:o,'v723 admission','container','{}'::jsonb)""",
                    a=agent, o=owner)
            con.run("""INSERT INTO agent_versions(id,agent_id,owner_id,seq,mode,runtime_kind)
                       VALUES(:v,:a,:o,1,'configured','container')""",
                    v=version, a=agent, o=owner)
            con.run("""INSERT INTO agent_publications(id,agent_id,owner_id,version_id)
                       VALUES(:p,:a,:o,:v)""", p=pub, a=agent, o=owner, v=version)
            con.run("""INSERT INTO agent_deployments(id,agent_id,owner_id,name,
                           publication_id,active_version_id,endpoint_token_hash)
                       VALUES(:d,:a,:o,'v723 admission',:p,:v,'h')""",
                    d=dep, a=agent, o=owner, p=pub, v=version)
            sessions = []
            for index in range(2):
                sid = "s-%s-%d" % (x, index)
                con.run("""INSERT INTO agent_sessions(id,agent_id,owner_id,
                               deployment_id,version_id)
                           VALUES(:s,:a,:o,:d,:v)""",
                        s=sid, a=agent, o=owner, d=dep, v=version)
                sessions.append(sid)
        self.product.set_admission_policy(
            owner, dep, 0, enabled=True, max_inflight=4,
            max_inflight_per_end_user=4, queue_limit=5,
            queue_timeout_seconds=60)
        self.set_quota("default", 1)
        with mock.patch.object(config, "SERVICE_ADMISSION", True), \
                mock.patch.object(config, "ADMISSION_TENANT_MAX_INFLIGHT", 4):
            first = self.product.create_turn(owner, sessions[0], "one")
            second = self.product.create_turn(owner, sessions[1], "two")
            self.assertEqual(first["admission_state"], "ADMITTED")
            self.assertEqual(second["admission_state"], "WAITING")
            self.set_quota("default", 2)
            promoted = self.product.promote_waiting(limit=10)
            self.assertIn(second["id"], [p["turn_id"] for p in promoted])

    def test_tenant_quota_store_roundtrip_inflight_limit(self):
        x = uuid.uuid4().hex[:8]
        uid = self.store.create_user("v723-q-" + x, token_hash("q" + x), "user")
        tenant = self.store.create_tenant("v723-q-" + x, uid)
        quota = self.store.set_tenant_quota(
            tenant["id"], version_limit=5, session_limit=2, usage_limit=100,
            inflight_limit=2)
        self.assertEqual(quota["inflight_limit"], 2)
        got = self.store.get_tenant_quota(tenant["id"])
        self.assertEqual(got["inflight_limit"], 2)
        with self.assertRaises(ValueError):
            self.store.set_tenant_quota(tenant["id"], inflight_limit=0)


def json_load(value):
    import json
    return json.loads(value) if isinstance(value, str) else value
