"""PostgreSQL admission regressions (independent *_test database only)."""
import os
import threading
import unittest
import uuid
from unittest import mock

from agentone import config
from agentone.product import AdmissionRejected, ProductStore
from agentone.store import PlatformStore

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping admission tests")
class AdmissionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from provider import task_ledger as L
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()

    def _chain(self, sessions=3, application_id=None, end_user_id=None):
        suffix = uuid.uuid4().hex[:8]
        if application_id:
            application_id = application_id + "-" + suffix
        owner = self.store.create_user("adm-" + suffix, "tok-" + suffix, "user")
        agent = "a-" + suffix
        version = "v-" + suffix
        pub = "p-" + suffix
        dep = "d-" + suffix
        with self.db._tx() as con:
            con.run("""INSERT INTO platform_agents(id,user_id,name,runtime_kind,spec)
                       VALUES(:a,:o,'admission agent','container','{}'::jsonb)""",
                    a=agent, o=owner)
            con.run("""INSERT INTO agent_versions(id,agent_id,owner_id,seq,mode,runtime_kind)
                       VALUES(:v,:a,:o,1,'configured','container')""",
                    v=version, a=agent, o=owner)
            con.run("""INSERT INTO agent_publications(id,agent_id,owner_id,version_id)
                       VALUES(:p,:a,:o,:v)""", p=pub, a=agent, o=owner, v=version)
            con.run("""INSERT INTO agent_deployments(id,agent_id,owner_id,name,
                           publication_id,active_version_id,endpoint_token_hash)
                       VALUES(:d,:a,:o,'admission service',:p,:v,'h')""",
                    d=dep, a=agent, o=owner, p=pub, v=version)
            if application_id:
                con.run("""INSERT INTO customer_applications(id,owner_id,name)
                           VALUES(:a,:o,'admission app')
                           ON CONFLICT (id) DO NOTHING""",
                        a=application_id, o=owner)
            session_ids = []
            for index in range(sessions):
                sid = "s-%s-%d" % (suffix, index)
                con.run("""INSERT INTO agent_sessions(id,agent_id,owner_id,
                               deployment_id,version_id,application_id,end_user_id)
                           VALUES(:s,:a,:o,:d,:v,:app,:eu)""",
                        s=sid, a=agent, o=owner, d=dep, v=version,
                        app=application_id, eu=end_user_id)
                session_ids.append(sid)
        return owner, dep, session_ids

    def test_service_limit_and_queue_are_atomic(self):
        owner, dep, sessions = self._chain()
        self.product.set_admission_policy(
            owner, dep, 0, enabled=True, max_inflight=1,
            max_inflight_per_end_user=1, queue_limit=1,
            queue_timeout_seconds=60)
        with mock.patch.object(config, "SERVICE_ADMISSION", True):
            first = self.product.create_turn(owner, sessions[0], "one")
            second = self.product.create_turn(owner, sessions[1], "two")
            self.assertEqual(first["admission_state"], "ADMITTED")
            self.assertEqual(second["admission_state"], "WAITING")
            with self.assertRaises(AdmissionRejected) as ctx:
                self.product.create_turn(owner, sessions[2], "three")
            self.assertEqual(ctx.exception.code, "ADMISSION_QUEUE_FULL")
            self.product.finish_turn(first["id"], "FAILED", error="test")
            promoted = self.product.promote_waiting(limit=10)
            self.assertIn(second["id"],
                          [item["turn_id"] for item in promoted])

    def test_concurrent_submissions_do_not_oversubscribe(self):
        owner, dep, sessions = self._chain(sessions=2)
        self.product.set_admission_policy(
            owner, dep, 0, enabled=True, max_inflight=1,
            max_inflight_per_end_user=1, queue_limit=2,
            queue_timeout_seconds=60)
        barrier = threading.Barrier(2)
        results = []

        def submit(session_id):
            from provider import task_ledger as L
            product = ProductStore(L.Ledger(DSN))
            barrier.wait()
            turn = product.create_turn(owner, session_id, "concurrent")
            results.append(turn["admission_state"])

        with mock.patch.object(config, "SERVICE_ADMISSION", True):
            threads = [threading.Thread(target=submit, args=(sid,))
                       for sid in sessions]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=20)
        self.assertEqual(sorted(results), ["ADMITTED", "WAITING"])

    def test_per_end_user_scope_does_not_block_other_user(self):
        owner, dep, sessions = self._chain()
        self.product.set_admission_policy(
            owner, dep, 0, enabled=True, max_inflight=3,
            max_inflight_per_end_user=1, queue_limit=5,
            queue_timeout_seconds=60)
        with mock.patch.object(config, "SERVICE_ADMISSION", True):
            first = self.product.create_turn(owner, sessions[0], "one")
            second = self.product.create_turn(owner, sessions[1], "two")
            other, dep2, other_sessions = self._chain(
                sessions=1, application_id="other-app", end_user_id="other-user")
            self.product.set_admission_policy(
                other, dep2, 0, enabled=True, max_inflight=3,
                max_inflight_per_end_user=1, queue_limit=5,
                queue_timeout_seconds=60)
            third = self.product.create_turn(other, other_sessions[0], "three")
            self.assertEqual(first["admission_state"], "ADMITTED")
            self.assertEqual(second["admission_state"], "WAITING")
            self.assertEqual(third["admission_state"], "ADMITTED")

    def test_policy_revision_conflict_and_validation(self):
        owner, dep, _ = self._chain(sessions=0)
        first = self.product.set_admission_policy(
            owner, dep, 0, enabled=True, max_inflight=2,
            max_inflight_per_end_user=1, queue_limit=2,
            queue_timeout_seconds=30)
        self.assertEqual(first["revision"], 1)
        with self.assertRaises(Exception):
            self.product.set_admission_policy(
                owner, dep, 0, enabled=True, max_inflight=2,
                max_inflight_per_end_user=1, queue_limit=2,
                queue_timeout_seconds=30)
        with self.assertRaises(Exception):
            self.product.set_admission_policy(
                owner, dep, 1, enabled=True, max_inflight=1,
                max_inflight_per_end_user=2, queue_limit=2,
                queue_timeout_seconds=30)

    def test_waiting_timeout_fails_turn_without_job(self):
        owner, dep, sessions = self._chain(sessions=2)
        self.product.set_admission_policy(
            owner, dep, 0, enabled=True, max_inflight=1,
            max_inflight_per_end_user=1, queue_limit=2,
            queue_timeout_seconds=60)
        with mock.patch.object(config, "SERVICE_ADMISSION", True):
            first = self.product.create_turn(owner, sessions[0], "one")
            waiting = self.product.create_turn(owner, sessions[1], "two")
            with self.db._tx() as con:
                con.run("""UPDATE agent_turns SET admission_deadline=now()-interval '1 second'
                            WHERE id=:i""", i=waiting["id"])
            expired = self.product.expire_waiting()
            self.assertIn(waiting["id"], expired)
            turn = self.product.get_turn(waiting["id"])
            self.assertEqual(turn["state"], "FAILED")
            self.assertIsNone(turn["job_id"])
            self.assertEqual(turn["admission_state"], "EXPIRED")


    def test_flag_off_drains_waiting_turns(self):
        owner, dep, sessions = self._chain(sessions=2)
        self.product.set_admission_policy(
            owner, dep, 0, enabled=True, max_inflight=1,
            max_inflight_per_end_user=1, queue_limit=2,
            queue_timeout_seconds=60)
        with mock.patch.object(config, "SERVICE_ADMISSION", True):
            first = self.product.create_turn(owner, sessions[0], "one")
            waiting = self.product.create_turn(owner, sessions[1], "two")
        self.product.finish_turn(first["id"], "FAILED", error="test")
        with mock.patch.object(config, "SERVICE_ADMISSION", False):
            promoted = self.product.promote_waiting(limit=10, force=True)
        self.assertIn(waiting["id"], [item["turn_id"] for item in promoted])
