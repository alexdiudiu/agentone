"""v72.4 minimal usage reconciliation on an independent PostgreSQL test DB.

Covers the two evidenced turn-usage discrepancies (missing write after a
crash between turn job attach and usage insert; duplicate write on concurrent
same-turn enqueue), event-key concurrency, actual second calls under the same
Job, primary/backup failover attempts, tenant/service attribution, and legacy
NULL event_key compatibility.
"""
import os
import time
import unittest
import uuid
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

from provider.task_ledger import Ledger, ensure_test_database, tenant_context
from agentone.product import ProductStore
from agentone.store import PlatformStore, token_hash
from agentone.turn_queue import enqueue_turn

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping v72.4 usage PG tests")
class UsageReconciliationPGTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Ledger(DSN)
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema()
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()

    def setUp(self):
        self._owners = []
        self._tenants = []

    def tearDown(self):
        with self.db._tx(privileged=True) as con:
            for owner in self._owners:
                con.run("""DELETE FROM agent_executions WHERE turn_id IN
                             (SELECT id FROM agent_turns WHERE owner_id=:o)""", o=owner)
                con.run("DELETE FROM agent_turns WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_sessions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_identities WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM platform_agents WHERE user_id=:o", o=owner)
                con.run("DELETE FROM usage_events WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM ledger_jobs WHERE tenant=:o", o=owner)
                con.run("DELETE FROM tenant_members WHERE user_id=:o", o=owner)
                con.run("DELETE FROM platform_users WHERE id=:o", o=owner)
            for tenant in self._tenants:
                con.run("DELETE FROM tenants WHERE id=:t", t=tenant)

    def _tenant_with_session(self, prefix="u"):
        username = prefix + "-" + uuid.uuid4().hex[:10]
        owner = self.store.create_user(username, token_hash(username), "user")
        tenant = self.store.create_tenant("v724-" + uuid.uuid4().hex[:8], owner)
        self._owners.append(owner)
        self._tenants.append(tenant["id"])
        with tenant_context(tenant["id"]):
            agent = self.store.create_agent(owner, "usage-agent", "container", {})
            version = self.product.create_version(
                owner, agent, "configured", "container", "usage test")
            publication = self.product.publish(owner, agent, version["id"])
            deployment = self.product.deploy(
                owner, agent, publication["id"], "usage-service",
                service_mode="session")
            session = self.product.create_session(
                owner, deployment["id"], "usage-session")
            return {"tenant": tenant["id"], "owner": owner, "agent": agent,
                    "version": version["id"], "deployment": deployment["id"],
                    "session": session["id"]}

    @staticmethod
    def _usage_rows(db, execution_id):
        with db._tx(privileged=True) as con:
            return [list(row) for row in con.run(
                """SELECT kind,quantity,unit,owner_id,tenant_id,session_id,
                          execution_id,event_key,detail
                     FROM usage_events WHERE execution_id=:e
                    ORDER BY created_at,id""", e=execution_id)]

    def test_crash_after_turn_attach_recovers_missing_usage_once(self):
        ctx = self._tenant_with_session("crash")
        with tenant_context(ctx["tenant"]):
            agent = self.store.get_agent(ctx["owner"], ctx["agent"])
            session = self.product.get_session(ctx["owner"], ctx["session"])
            self.assertEqual(session["tenant_id"], ctx["tenant"])
            turn = self.product.create_turn(ctx["owner"], ctx["session"], "hello")
            # Crash after attach_turn_job/create_execution, before record_usage.
            with mock.patch.object(self.product, "create_execution",
                                   side_effect=RuntimeError("simulated crash")):
                with self.assertRaises(RuntimeError):
                    enqueue_turn(self.db, self.product, agent, session, turn["id"])
            attached = self.product.get_turn(turn["id"])
            self.assertTrue(attached["job_id"])
            self.assertEqual(self._usage_rows(self.db, attached["job_id"]), [])
            # Retried enqueue takes the early return path and must repair usage.
            job = enqueue_turn(self.db, self.product, agent, session, turn["id"])
            self.assertEqual(job, attached["job_id"])
            rows = self._usage_rows(self.db, job)
            self.assertEqual(len(rows), 1)
            kind, qty, unit, owner, tenant, sid, execution, key, _ = rows[0]
            self.assertEqual((kind, qty, unit, owner, tenant, sid, execution),
                             ("turn", 1, "turn", ctx["owner"], ctx["tenant"],
                              ctx["session"], job))
            self.assertEqual(key, "turn:" + turn["id"])
            # A third replay is still one turn event.
            self.assertEqual(enqueue_turn(self.db, self.product, agent, session,
                                          turn["id"]), job)
            self.assertEqual(len(self._usage_rows(self.db, job)), 1)

    def test_legacy_null_event_key_turn_usage_is_not_duplicated_on_replay(self):
        ctx = self._tenant_with_session("legacy")
        with tenant_context(ctx["tenant"]):
            agent = self.store.get_agent(ctx["owner"], ctx["agent"])
            session = self.product.get_session(ctx["owner"], ctx["session"])
            turn = self.product.create_turn(ctx["owner"], ctx["session"], "old")
            job = self.db.enqueue(
                "agent_turn",
                {"kind": "agent_turn", "agent_id": ctx["agent"],
                 "session_id": ctx["session"], "version_id": ctx["version"],
                 "turn_id": turn["id"]},
                idempotency_key=turn["id"], tenant=ctx["owner"])
            self.product.attach_turn_job(turn["id"], job)
            self.product.create_execution(turn, job, "container", ctx["version"])
            # Historical row written before event_key existed.
            self.assertTrue(self.product.record_usage(
                ctx["owner"], "turn", 1, "turn", agent_id=ctx["agent"],
                session_id=ctx["session"], execution_id=job,
                tenant_id=ctx["tenant"]))
            self.assertEqual(enqueue_turn(self.db, self.product, agent, session,
                                          turn["id"]), job)
            rows = self._usage_rows(self.db, job)
            self.assertEqual(len(rows), 1)
            self.assertIsNone(rows[0][7])

    def test_event_key_concurrent_convergence_second_call_and_service_summary(self):
        ctx = self._tenant_with_session("evt")
        with tenant_context(ctx["tenant"]):
            agent = self.store.get_agent(ctx["owner"], ctx["agent"])
            session = self.product.get_session(ctx["owner"], ctx["session"])
            turn = self.product.create_turn(ctx["owner"], ctx["session"], "hello")
            job = enqueue_turn(self.db, self.product, agent, session, turn["id"])
            started = time.monotonic()
            key = "inference:req-concurrent:primary"

            def write_same(_):
                with tenant_context(ctx["tenant"]):
                    return self.product.record_model_usage(
                        session, job, "inference", "conn-a", started,
                        {"usage": {"input_tokens": 3, "output_tokens": 2}},
                        event_key=key)

            with ThreadPoolExecutor(max_workers=8) as pool:
                results = list(pool.map(write_same, range(8)))
            self.assertEqual(results.count(True), 1)
            self.assertEqual(results.count(False), 7)
            # A distinct actual call under the same Job has a distinct key.
            self.assertTrue(self.product.record_model_usage(
                session, job, "inference", "conn-a", started,
                {"usage": {"input_tokens": 4, "output_tokens": 1}},
                event_key="inference:req-second:primary"))
            # Legacy NULL-key events remain writable and are not blocked by
            # the partial unique index.
            self.assertTrue(self.product.record_model_usage(
                session, job, "inference", "conn-a", started, {"usage": {}}))
            self.assertTrue(self.product.record_model_usage(
                session, job, "inference", "conn-a", started, {"usage": {}}))
            rows = self._usage_rows(self.db, job)
            turn_rows = [r for r in rows if r[0] == "turn"]
            model_rows = [r for r in rows if r[0] == "model_call"]
            self.assertEqual(len(turn_rows), 1)
            self.assertEqual(len(model_rows), 4)
            self.assertEqual(sum(1 for r in model_rows if r[7] == key), 1)
            self.assertEqual(sum(1 for r in model_rows if r[7] is None), 2)
            summary = self.product.usage_by_service(ctx["owner"])["items"]
            item = [row for row in summary
                    if row["deployment_id"] == ctx["deployment"]]
            self.assertEqual(len(item), 1)
            self.assertEqual((item[0]["turns"], item[0]["model_calls"],
                              item[0]["input_tokens"], item[0]["output_tokens"]),
                             (1, 4, 7, 3))
            totals = self.product.usage(ctx["owner"])["totals"]
            self.assertEqual(totals["turn"], 1)
            self.assertEqual(totals["model_call"], 4)

    def test_attribution_failover_and_cross_tenant_event_key_isolation(self):
        a = self._tenant_with_session("attr-a")
        b = self._tenant_with_session("attr-b")
        started = time.monotonic()
        with tenant_context(a["tenant"]):
            session_a = self.product.get_session(a["owner"], a["session"])
            endpoint_a = self.product.get_endpoint_session(a["owner"], a["session"])
            self.assertEqual(session_a["tenant_id"], a["tenant"])
            self.assertEqual(endpoint_a["tenant_id"], a["tenant"])
            agent_a = self.store.get_agent(a["owner"], a["agent"])
            turn_a = self.product.create_turn(a["owner"], a["session"], "attr")
            job_a = enqueue_turn(self.db, self.product, agent_a, session_a,
                                 turn_a["id"])
            # Primary failed and backup succeeded: two real attempts, two
            # distinct usage events under the same Job.
            self.assertTrue(self.product.record_model_usage(
                session_a, job_a, "inference", "primary-conn", started,
                event_key="inference:req-failover:primary"))
            self.assertTrue(self.product.record_model_usage(
                session_a, job_a, "inference", "backup-conn", started,
                {"usage": {"input_tokens": 5, "output_tokens": 7}},
                event_key="inference:req-failover:backup"))
            # Replaying the backup event write does not add a third event.
            self.assertFalse(self.product.record_model_usage(
                session_a, job_a, "inference", "backup-conn", started,
                {"usage": {"input_tokens": 5, "output_tokens": 7}},
                event_key="inference:req-failover:backup"))
        # A caller with a different ambient tenant still attributes the model
        # event to the session's tenant, not the ambient one.
        with tenant_context(b["tenant"]):
            self.assertTrue(self.product.record_model_usage(
                session_a, job_a, "inference", "backup-conn", started,
                {"usage": {"input_tokens": 2, "output_tokens": 1}},
                event_key="inference:req-ambient:primary"))
            # Same event_key string under tenant B is a separate tenant scope.
            session_b = self.product.get_session(b["owner"], b["session"])
            self.assertTrue(self.product.record_model_usage(
                session_b, "job-b", "inference", "conn-b", started,
                {"usage": {"input_tokens": 1, "output_tokens": 1}},
                event_key="inference:req-ambient:primary"))
            self.assertEqual(self.product.usage(b["owner"])["totals"].get("turn", 0), 0)
        with tenant_context(a["tenant"]):
            rows = self._usage_rows(self.db, job_a)
            model_rows = [r for r in rows if r[0].startswith("model_call")]
            self.assertEqual(len(model_rows), 3)
            by_kind = {}
            for row in model_rows:
                by_kind.setdefault((row[0], row[8]["connection_id"]), 0)
                by_kind[(row[0], row[8]["connection_id"])] += 1
            self.assertEqual(by_kind, {
                ("model_call_failed", "primary-conn"): 1,
                ("model_call", "backup-conn"): 2,
            })
            self.assertTrue(all(row[4] == a["tenant"] for row in rows))
            summary = self.product.usage_by_service(a["owner"])["items"]
            item = [row for row in summary if row["deployment_id"] == a["deployment"]]
            self.assertEqual(len(item), 1)
            self.assertEqual((item[0]["turns"], item[0]["model_calls"],
                              item[0]["input_tokens"], item[0]["output_tokens"]),
                             (1, 2, 7, 8))
            usage = {row["connection_id"]: row
                     for row in self.product.model_usage(a["owner"])["items"]}
            self.assertEqual((usage["primary-conn"]["succeeded"],
                              usage["primary-conn"]["failed"]), (0, 1))
            self.assertEqual((usage["backup-conn"]["succeeded"],
                              usage["backup-conn"]["failed"],
                              usage["backup-conn"]["input_tokens"],
                              usage["backup-conn"]["output_tokens"]), (2, 0, 7, 8))
        with tenant_context(b["tenant"]):
            # Tenant B sees only its own event under the shared key string.
            self.assertEqual(self.product.usage(b["owner"])["totals"],
                             {"model_call": 1})
            self.assertEqual(self._usage_rows(self.db, "job-b")[0][4], b["tenant"])
        with self.db._tx(privileged=True) as con:
            count = con.run(
                """SELECT count(*) FROM usage_events
                    WHERE event_key='inference:req-ambient:primary'""")[0][0]
        self.assertEqual(int(count), 2)
