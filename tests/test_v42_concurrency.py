"""PostgreSQL concurrency regressions for v42 review blockers.

Requires LEDGER_DSN pointing at a dedicated ``*_test`` database and no
external Qdrant/embedder (those calls are mocked).
"""

import json
import os
import threading
import time
import unittest
from unittest import mock

from provider import task_ledger as L
from agentone import capabilities, config, knowledge_index, memory_index, worker
from agentone import product as product_module
from agentone.product import ProductStore
from agentone.worker import _close_adopted_atomic

DSN = os.environ.get("LEDGER_DSN")


class FakeProduct:
    def __init__(self, turn_state="SUCCEEDED"):
        self.turn_state = turn_state
        self.reads = 0
        self.writes = 0

    def get_turn(self, turn_id):
        self.reads += 1
        return {"id": turn_id, "state": self.turn_state,
                "assistant_message": "ok", "result": {}}

    def finish_turn(self, *args, **kwargs):
        self.writes += 1
        return True

    def update_execution(self, *args, **kwargs):
        self.writes += 1

    def notify_event(self, *args, **kwargs):
        return 0


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping concurrency tests")
class V42ConcurrencyTests(unittest.TestCase):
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
        PolicyStore(cls.db).init()
        capabilities.CapabilityStore(cls.db).init()

    def setUp(self):
        with self.db._tx() as con:
            for table in ("tool_approvals", "runtime_pool_entries", "workspace_storage_audits", "workspace_staging", "memory_facts", "memory_fact_changes", "memory_items",
                          "memory_events", "agent_execution_events",
                          "skill_versions", "skills", "knowledge_bases",
                          "mcp_servers", "notification_channels", "owner_quotas",
                          "model_connections",
                          "knowledge_chunks", "knowledge_ingestions",
                          "knowledge_versions", "knowledge_documents",
                          "agent_executions", "agent_turns", "session_files",
                          "session_file_versions", "agent_sessions",
                          "agent_service_revisions", "agent_deployments",
                          "agent_publications", "agent_versions", "agent_drafts",
                          "platform_agents"):
                con.run("DELETE FROM %s" % table)
            con.run("DELETE FROM tenant_members")
            con.run("DELETE FROM tenants")
            con.run("DELETE FROM ledger_events")
            con.run("DELETE FROM ledger_observations")
            con.run("DELETE FROM ledger_effects")
            con.run("DELETE FROM ledger_jobs")
            con.run("DELETE FROM platform_users")
            con.run("INSERT INTO platform_users(id,username,token_hash,role) "
                    "VALUES('u1','u1','h1','user')")

    def _agent_chain(self, job_id):
        with self.db._tx() as con:
            con.run("""INSERT INTO platform_agents(id,user_id,name,runtime_kind,spec)
                       VALUES('a1','u1','agent','container','{}'::jsonb)""")
            con.run("""INSERT INTO agent_versions(id,agent_id,owner_id,seq,mode,
                           runtime_kind) VALUES('v1','a1','u1',1,'configured','container')""")
            con.run("""INSERT INTO agent_publications(id,agent_id,owner_id,version_id)
                       VALUES('p1','a1','u1','v1')""")
            con.run("""INSERT INTO agent_deployments(id,agent_id,owner_id,name,
                           publication_id,active_version_id,endpoint_token_hash)
                       VALUES('d1','a1','u1','svc','p1','v1','h')""")
            con.run("""INSERT INTO agent_sessions(id,agent_id,owner_id,deployment_id,
                           version_id) VALUES('s1','a1','u1','d1','v1')""")
            con.run("""INSERT INTO agent_turns(id,session_id,owner_id,seq,input_text,
                           state,job_id) VALUES('t1','s1','u1',1,'hi','RUNNING',:j)""",
                    j=job_id)
            con.run("""INSERT INTO agent_executions(id,turn_id,job_id,runtime_kind,
                           version_id,state)
                       VALUES('e1','t1',:j,'container','v1','RUNNING')""", j=job_id)

    def _running_job(self):
        job_id = self.db.enqueue("agent_turn", {"kind": "agent_turn"}, tenant="u1")
        claimed = self.db.claim("w1", lease_seconds=60)
        self.db.start(job_id, "w1", claimed["fence_token"])
        self._agent_chain(job_id)
        return job_id, claimed["fence_token"]

    def test_valid_fence_timeout_closes_turn_execution_and_ledger(self):
        job_id, fence = self._running_job()
        closed = _close_adopted_atomic(
            self.db, FakeProduct("RUNNING"), None, job_id, None, "w1", fence,
            "t1", turn={"state": "RUNNING"}, error="adopted execution timed out")
        self.assertTrue(closed)
        self.assertEqual(self.db.get(job_id)["state"], "FAILED")
        with self.db._tx() as con:
            turn = con.run("SELECT state,error FROM agent_turns WHERE id='t1'")[0]
            execution = con.run(
                "SELECT state FROM agent_executions WHERE job_id=:j",
                j=job_id)[0][0]
        self.assertEqual(turn[0], "FAILED")
        self.assertIn("timed out", turn[1])
        self.assertEqual(execution, "FAILED")

    def test_mid_turn_checkpoint_is_monotonic_and_active_only(self):
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        self.assertTrue(product.save_turn_checkpoint(
            job_id, {"messages": [{"role": "user", "content": "x"}]}, 1, False))
        self.assertFalse(product.save_turn_checkpoint(job_id, {"messages": []}, 1, True))
        self.assertTrue(product.save_turn_checkpoint(
            job_id, {"messages": [], "round": 2}, 2, True))
        with self.db._tx() as con:
            row = con.run("""SELECT checkpoint,checkpoint_seq,checkpoint_safe
                               FROM agent_turns WHERE id='t1'""")[0]
            events = con.run("""SELECT count(*) FROM agent_execution_events
                                  WHERE job_id=:j AND stage='loop_checkpoint'""",
                             j=job_id)[0][0]
        self.assertEqual(row[0], {"messages": [], "round": 2})
        self.assertEqual(row[1], 2)
        self.assertTrue(row[2])
        self.assertEqual(events, 2)
        with self.assertRaises(Exception):
            product.save_turn_checkpoint(job_id, {"blob": "x" * 40000}, 3, True)
        with self.db._tx() as con:
            con.run("UPDATE agent_turns SET state='SUCCEEDED' WHERE id='t1'")
        with self.assertRaises(Exception):
            product.save_turn_checkpoint(job_id, {"messages": []}, 4, True)

    def test_tool_approval_is_idempotent_owner_scoped_and_expires(self):
        from agentone.product import ProductError
        product = ProductStore(self.db)
        payload = {"kind": "code_tool", "command": "python3 -c print(1)"}
        first = product.create_tool_approval("u1", "job-approval", "code", payload)
        again = product.create_tool_approval("u1", "job-approval", "code", payload)
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(product.list_tool_approvals("u1", state="PENDING")[0]["id"],
                         first["id"])
        self.assertEqual(product.decide_tool_approval(
            "u1", first["id"], "approve", "u1")["state"], "APPROVED")
        self.assertEqual(product.await_tool_approval("u1", first["id"], timeout=2),
                         "APPROVED")
        with self.assertRaises(ProductError):
            product.decide_tool_approval("u1", first["id"], "reject", "u1")
        other = product.create_tool_approval("u2", "job-approval", "code", payload)
        self.assertNotEqual(other["id"], first["id"])
        with self.assertRaises(ProductError):
            product.decide_tool_approval("u2", first["id"], "approve", "u2")
        reject = product.create_tool_approval(
            "u1", "job-approval", "code", {"kind": "code_tool", "command": "x"})
        product.decide_tool_approval("u1", reject["id"], "reject", "u1")
        self.assertEqual(product.await_tool_approval("u1", reject["id"], timeout=2),
                         "REJECTED")
        stale = product.create_tool_approval(
            "u1", "job-approval", "code", {"kind": "code_tool", "command": "y"})
        with self.db._tx() as con:
            con.run("""UPDATE tool_approvals
                          SET created_at=now()-interval '11 minutes'
                        WHERE id=:i""", i=stale["id"])
        self.assertEqual(product.await_tool_approval("u1", stale["id"], timeout=2),
                         "EXPIRED")
        self.assertEqual(product.list_tool_approvals("u1", state="APPROVED")[0]["id"],
                         first["id"])

    def test_rejected_approval_converges_turn_job_and_execution(self):
        job_id, _fence = self._running_job()
        product = ProductStore(self.db)
        approval = product.create_tool_approval(
            "u1", job_id, "code", {"kind": "code_tool", "command": "x"})
        product.decide_tool_approval("u1", approval["id"], "reject", "u1")
        with self.db._tx() as con:
            turn = con.run("SELECT state,error FROM agent_turns WHERE id='t1'")[0]
            execution = con.run(
                "SELECT state FROM agent_executions WHERE job_id=:j",
                j=job_id)[0][0]
        self.assertEqual(turn[0], "FAILED")
        self.assertIn("rejected", turn[1])
        self.assertEqual(execution, "FAILED")
        self.assertEqual(self.db.get(job_id)["state"], "CANCELLED")

    def test_approval_decision_refuses_stale_pending(self):
        from agentone.product import ProductError
        product = ProductStore(self.db)
        approval = product.create_tool_approval(
            "u1", "job-stale", "code", {"kind": "code_tool", "command": "x"})
        with self.db._tx() as con:
            con.run("""UPDATE tool_approvals
                          SET created_at=now()-interval '11 minutes'
                        WHERE id=:i""", i=approval["id"])
        with self.assertRaisesRegex(ProductError, "expired"):
            product.decide_tool_approval("u1", approval["id"], "approve", "u1")
        with self.db._tx() as con:
            self.assertEqual(con.run(
                "SELECT state FROM tool_approvals WHERE id=:i",
                i=approval["id"])[0][0], "EXPIRED")

    def test_resume_requires_safe_checkpoint_and_no_pending_tools(self):
        from agentone.product import ProductError
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        checkpoint = {"messages": [{"role": "user", "content": "数到 300"}],
                      "round": 2}
        self.assertTrue(product.save_turn_checkpoint(job_id, checkpoint, 2, True))
        self.db.fail(job_id, "w1", fence, "runtime disappeared")
        self.assertTrue(product.finish_turn("t1", "FAILED", error="runtime disappeared"))
        self.assertEqual(product.get_turn("t1")["checkpoint"], checkpoint)
        with self.db._tx() as con:
            con.run("UPDATE agent_turns SET checkpoint_safe=FALSE WHERE id='t1'")
        with self.assertRaises(ProductError):
            product.resume_turn("u1", "t1")
        with self.db._tx() as con:
            con.run("UPDATE agent_turns SET checkpoint_safe=TRUE WHERE id='t1'")
        tool = self.db.enqueue("code_tool", {"kind": "code_tool",
                                             "parent_job_id": job_id},
                               tenant="u1")
        with self.assertRaisesRegex(ProductError, "unresolved"):
            product.resume_turn("u1", "t1")
        with self.db._tx() as con:
            con.run("DELETE FROM ledger_jobs WHERE id=:j", j=tool)
        resumed = product.resume_turn("u1", "t1")
        self.assertEqual(resumed["resume_of"], "t1")
        self.assertEqual(resumed["seq"], 2)
        self.assertEqual(product.turn_resume_checkpoint(resumed["id"]), checkpoint)
        self.assertEqual(product.list_turns("u1", "s1")[-1]["resume_of"], "t1")
        with self.assertRaises(ProductError):
            product.resume_turn("u2", "t1")
        with self.assertRaises(ProductError):
            product.resume_turn("u1", resumed["id"])

    def test_resume_refuses_exhausted_loop_budget(self):
        from agentone import loop_budget
        from agentone.product import ProductError

        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        product.save_turn_checkpoint(job_id, {"messages": [], "round": 1}, 1, True)
        with self.db._tx() as con:
            loop_budget.start(con, job_id, {}, {})
            con.run("UPDATE loop_budgets SET exhausted='model' WHERE job_id=:j",
                    j=job_id)
        self.db.fail(job_id, "w1", fence, "Loop model budget exhausted")
        product.finish_turn("t1", "FAILED", error="Loop model budget exhausted")

        with self.assertRaisesRegex(ProductError, "budget exhausted"):
            product.resume_turn("u1", "t1")
        self.assertEqual(len(product.list_turns("u1", "s1")), 1)

    def test_auto_resume_safe_turn_once_when_enabled(self):
        from agentone import auto_resume
        from agentone.store import PlatformStore
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        store = PlatformStore(self.db)
        product.save_turn_checkpoint(
            job_id, {"messages": [{"role": "user", "content": "x"}],
                     "round": 1}, 1, True)
        self.db.fail(job_id, "w1", fence, "runtime disappeared")
        product.finish_turn("t1", "FAILED", error="runtime disappeared")
        with mock.patch.object(config, "AUTO_RESUME_SAFE_CHECKPOINTS", False):
            self.assertEqual(auto_resume.run_once(self.db, product, store), [])
        with mock.patch.object(config, "AUTO_RESUME_SAFE_CHECKPOINTS", True):
            first = auto_resume.run_once(self.db, product, store)
            self.assertEqual(len(first), 1)
            resumed = product.get_turn(first[0]["resumed"])
            self.assertEqual(resumed["resume_of"], "t1")
            self.assertEqual(resumed["state"], "QUEUED")
            self.assertIsNotNone(resumed["job_id"])
            self.assertEqual(auto_resume.run_once(self.db, product, store), [])

    def test_unknown_tool_effect_blocks_resume_until_owner_resolves(self):
        from agentone.product import ProductError
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        product.save_turn_checkpoint(job_id, {"messages": [], "round": 2}, 2, True)
        self.db.fail(job_id, "w1", fence, "runtime disappeared")
        product.finish_turn("t1", "FAILED", error="runtime disappeared")
        tool = self.db.enqueue("code_tool", {"kind": "code_tool",
                                             "parent_job_id": job_id},
                               tenant="u1")
        with self.db._tx() as con:
            con.run("""UPDATE ledger_jobs SET state='FAILED',
                           release_state='RELEASED' WHERE id=:j""", j=tool)
            con.run("""INSERT INTO ledger_effects(job_id,effect_key,request_hash,
                           state,fence_token,owner)
                       VALUES(:j,'run','h','UNKNOWN',1,'w1')""", j=tool)
        with self.assertRaisesRegex(ProductError, "unresolved"):
            product.resume_turn("u1", "t1")
        effects = product.list_tool_effects("u1", "t1")
        self.assertEqual(effects[0]["job_id"], tool)
        self.assertEqual(effects[0]["effect_state"], "UNKNOWN")
        resolved = product.resolve_tool_effect(
            "u1", "t1", tool, "not_applied", "u1")
        self.assertEqual(resolved["effect_state"], "NOT_APPLIED")
        with self.assertRaises(ProductError):
            product.resolve_tool_effect("u1", "t1", tool, "applied", "u1")
        resumed = product.resume_turn("u1", "t1")
        self.assertEqual(resumed["resume_of"], "t1")

    def test_callback_success_before_lock_preserves_full_result(self):
        job_id, fence = self._running_job()
        with self.db._tx() as con:
            con.run("""UPDATE agent_turns SET state='SUCCEEDED',
                       assistant_message='late answer',
                       result='{"answer": 42}'::jsonb WHERE id='t1'""")
        # A stale pre-lock snapshot must not overwrite the locked result.
        closed = _close_adopted_atomic(
            self.db, FakeProduct("RUNNING"), None, job_id, None, "w1", fence,
            "t1", turn={"state": "RUNNING"}, error="timed out")
        self.assertTrue(closed)
        row = self.db.get(job_id)
        self.assertEqual(row["state"], "SUCCEEDED")
        self.assertEqual(row["result"]["stdout"], "late answer")
        self.assertEqual(row["result"]["result"], {"answer": 42})
        with self.db._tx() as con:
            self.assertEqual(
                con.run("SELECT state FROM agent_executions WHERE job_id=:j",
                        j=job_id)[0][0], "SUCCEEDED")

    def _fact(self, fid, state, revision, supersedes=None):
        import hashlib
        text = "fact-" + fid
        with self.db._tx() as con:
            con.run(
                """INSERT INTO memory_facts(
                       id,owner_id,agent_id,scope,text,state,extractor,
                       content_sha256,index_state,revision,supersedes)
                   VALUES(:i,'u1','g1','long_term',:t,:s,'test',
                          :h,'INDEXED',:r,:sup)""",
                i=fid, t=text, s=state,
                h=hashlib.sha256(text.encode()).hexdigest(),
                r=revision, sup=supersedes)

    def test_expired_fact_cleanup_is_atomic_and_audited_once(self):
        self._fact("expired", "ACTIVE", 1)
        self._fact("live", "ACTIVE", 1)
        self._fact("candidate", "CANDIDATE", 1)
        with self.db._tx() as con:
            con.run("""UPDATE memory_facts SET expires_at=now()-interval '1 day'
                        WHERE id IN ('expired','candidate')""")
        enqueue = self.db.enqueue

        def fail_after_insert(*args, **kwargs):
            enqueue(*args, **kwargs)
            raise RuntimeError("expiry enqueue failed")

        with mock.patch.object(self.db, "enqueue", side_effect=fail_after_insert):
            with self.assertRaisesRegex(RuntimeError, "expiry enqueue failed"):
                memory_index.expire_facts(self.db)
        with self.db._tx() as con:
            self.assertEqual(con.run(
                "SELECT state,revision FROM memory_facts WHERE id='expired'")[0],
                ["ACTIVE", 1])
            self.assertEqual(con.run(
                "SELECT count(*) FROM memory_events WHERE action='expire'")[0][0], 0)

        self.assertEqual(memory_index.expire_facts(self.db), 1)
        self.assertEqual(memory_index.expire_facts(self.db), 0)
        with self.db._tx() as con:
            rows = con.run("SELECT id,state,revision FROM memory_facts ORDER BY id")
            self.assertEqual([tuple(row) for row in rows], [
                ("candidate", "CANDIDATE", 1), ("expired", "DELETED", 2),
                ("live", "ACTIVE", 1)])
            self.assertEqual(con.run(
                "SELECT count(*) FROM memory_events WHERE action='expire'")[0][0], 1)
            self.assertEqual(con.run(
                """SELECT payload->>'action',payload->>'revision' FROM ledger_jobs
                    WHERE kind='memory_index' AND payload->>'id'='expired'""")[0],
                ["delete", "2"])

    def test_vector_audit_repairs_missing_points_and_preserves_new_revision(self):
        self._fact("a-missing", "ACTIVE", 1)
        self._fact("b-newer", "ACTIVE", 1)

        def retrieve(_ids, name=None):
            with self.db._tx() as con:
                con.run("""UPDATE memory_facts SET revision=2,index_state='PENDING'
                            WHERE id='b-newer'""")
            return {"result": []}

        with mock.patch.object(memory_index.ai, "retrieve_points", side_effect=retrieve):
            self.assertEqual(memory_index.audit_index_page(self.db, "fact"), "b-newer")
        with self.db._tx() as con:
            rows = con.run(
                """SELECT payload->>'id',payload->>'revision' FROM ledger_jobs
                    WHERE kind='memory_index'""")
            self.assertEqual([tuple(row) for row in rows], [("a-missing", "1")])
            self.assertEqual(con.run(
                "SELECT revision,index_state FROM memory_facts WHERE id='b-newer'")[0],
                [2, "PENDING"])
        self.assertEqual(memory_index.audit_index_page(self.db, "fact", "b-newer"), "")

    def test_model_delta_replay_is_scoped_and_stops_at_terminal(self):
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        self.assertTrue(product.record_model_delta("u1", job_id, "first"))
        self.assertFalse(product.record_model_delta("other", job_id, "private"))
        first = product.session_events("u1", "s1")
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["text"], "first")
        self.assertEqual(product.session_events("other", "s1"), [])
        self.assertTrue(product.record_model_delta("u1", job_id, "second"))
        replay = product.session_events("u1", "s1", after=first[0]["id"])
        self.assertEqual([event["text"] for event in replay], ["second"])
        product.record_execution_event(job_id, "workspace_ready")
        product.record_execution_event(job_id, "workspace_ready")
        self.db.fail(job_id, "w1", fence, "cancelled fixture")
        self.assertFalse(product.record_model_delta("u1", job_id, "late"))
        events = product.session_events("u1", "s1")
        self.assertEqual(len(events), 3)
        self.assertEqual(sum(event["stage"] == "workspace_ready" for event in events), 1)

    def test_workspace_receipts_preserve_versions_and_reobserve_late_objects(self):
        from agentone import workspace_staging
        self._running_job()
        product = ProductStore(self.db)
        objects = {"first": b"binary", "duplicate": b"binary"}
        storage = mock.Mock()
        storage.delete.side_effect = lambda bucket, key: objects.pop(key, None) is not False
        storage.get.side_effect = lambda bucket, key: objects.get(key)
        product.register_workspace_stage("u1", "s1", "first")
        first = product.commit_file("u1", "s1", "file.bin", b"binary", object_key="first")
        product.register_workspace_stage("u1", "s1", "duplicate")
        retry = product.commit_file("u1", "s1", "file.bin", b"binary", object_key="duplicate")
        self.assertEqual(first["version"], retry["version"])
        self.assertEqual(product.file_object_key("u1", "s1", "file.bin"), "first")
        self.assertEqual(workspace_staging.cleanup(self.db, storage), 1)
        self.assertEqual(objects, {"first": b"binary"})
        objects["duplicate"] = b"late write"
        with self.db._tx() as con:
            con.run("UPDATE workspace_staging SET next_check_at=now() WHERE object_key='duplicate'")
        self.assertEqual(workspace_staging.cleanup(self.db, storage), 1)
        self.assertEqual(objects, {"first": b"binary"})
        with self.db._tx() as con:
            con.run("UPDATE workspace_staging SET state='CLEANUP',next_check_at=now() WHERE object_key='first'")
        workspace_staging.cleanup(self.db, storage)
        self.assertEqual(objects, {"first": b"binary"})

    def test_cleaned_workspace_stage_cannot_publish_metadata(self):
        from agentone import workspace_staging
        self._running_job()
        product = ProductStore(self.db)
        product.register_workspace_stage("u1", "s1", "expired")
        with self.db._tx() as con:
            con.run("""UPDATE workspace_staging SET expires_at=now()-interval '1 minute',
                       next_check_at=now() WHERE object_key='expired'""")
        storage = mock.Mock()
        storage.delete.return_value = True
        storage.get.return_value = None
        workspace_staging.cleanup(self.db, storage)
        with self.assertRaisesRegex(Exception, "stage expired"):
            product.commit_file("u1", "s1", "late.bin", b"late", object_key="expired")
        self.assertIsNone(product.file("u1", "s1", "late.bin"))
        with self.db._tx() as con:
            self.assertEqual(con.run(
                "SELECT state FROM workspace_staging WHERE object_key='expired'")[0][0], "CLEANED")

    def test_storage_audit_counts_untracked_objects_without_deleting_them(self):
        from agentone import workspace_staging
        self._running_job()
        product = ProductStore(self.db)
        for key in ("referenced", "staged", "missing"):
            product.register_workspace_stage("u1", "s1", key)
        product.commit_file("u1", "s1", "file.bin", b"binary", object_key="referenced")
        storage = mock.Mock()
        storage.list.return_value = ["referenced", "staged", "unknown"]
        counts = workspace_staging.audit_storage(self.db, storage)
        self.assertEqual(counts, {"object_count": 3, "referenced_count": 1,
                                 "registered_unreferenced_count": 1, "untracked_count": 1})
        storage.delete.assert_not_called()
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT untracked_count FROM workspace_storage_audits")[0][0], 1)

    def _ready_pool(self):
        from agentone import warm_pool
        target = mock.patch.object(worker.config, "CUBE_WARM_POOL_TARGET", 1)
        target.start()
        self.addCleanup(target.stop)
        generation = mock.patch.object(worker.config, "CUBE_POOL_TEMPLATE_FINGERPRINT", "fixture-template")
        generation.start()
        self.addCleanup(generation.stop)
        adapter = mock.Mock()
        adapter.template_fingerprint.return_value = "fixture-template"
        adapter.create_pool.return_value = "warm-ref"
        adapter.run.return_value = {"exit_code": 0}
        manager = warm_pool.CubePoolManager(self.db, lambda kind, payload: adapter)
        reserved = manager._reserve()
        manager._populate(reserved)
        return manager, reserved, adapter

    def test_pool_reservation_is_never_visible_as_unowned_queued_work(self):
        from agentone import warm_pool
        manager = warm_pool.CubePoolManager(self.db, mock.Mock())
        original = self.db.claim
        other = L.Ledger(DSN)

        def claim_reserved(*args, **kwargs):
            self.assertIsNotNone(kwargs.get("connection"))
            self.assertIsNone(other.claim("ordinary-worker"))
            return original(*args, **kwargs)

        with (
            mock.patch.object(worker.config, "CUBE_WARM_POOL_TARGET", 1),
            mock.patch.object(worker.config, "CUBE_POOL_TEMPLATE_FINGERPRINT", "fixture-template"),
            mock.patch.object(self.db, "claim", side_effect=claim_reserved),
        ):
            reserved = manager._reserve()
        self.assertEqual(self.db.get(reserved[1])["state"], "RUNNING")
        self.assertIsNone(other.claim("ordinary-worker"))

    def test_pool_claim_transfers_release_responsibility_and_protects_orphan_scan(self):
        from agentone import warm_pool
        manager, reserved, adapter = self._ready_pool()
        job_id, fence = self._running_job()
        self.assertEqual(warm_pool.claim(self.db, job_id, "w1", fence), "warm-ref")
        parent = self.db.get(reserved[1])
        self.assertEqual((parent["state"], parent["release_state"]), ("SUCCEEDED", "TRANSFERRED"))
        self.assertEqual(self.db.get(job_id)["runtime_ref"], "warm-ref")
        self.assertTrue(self.db.runtime_has_active_owner("cube", "warm-ref"))
        cube = mock.Mock()
        cube.list_managed.return_value = [(reserved[1], "warm-ref", 700, reserved[2])]
        empty = mock.Mock()
        empty.list_managed.return_value = []
        worker.sweep_orphans(self.db, adapter_factory=lambda kind, payload: cube if kind == "cube" else empty)
        cube.delete.assert_not_called()
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT state,claimed_job_id FROM runtime_pool_entries")[0],
                             ["CLAIMED", job_id])
        self.assertNotIn("data_token", adapter.create_pool.call_args.args[2])

    def test_claimed_cube_guest_is_retired_after_task_release(self):
        from agentone import warm_pool
        manager, reserved, adapter = self._ready_pool()
        job_id, fence = self._running_job()
        self.assertEqual(warm_pool.claim(self.db, job_id, "w1", fence), "warm-ref")
        self.assertTrue(self.db.runtime_pool_claim(job_id, "warm-ref"))
        self.assertFalse(self.db.runtime_pool_claim(job_id, "other-ref"))
        manager._sync()
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT state FROM runtime_pool_entries")[0][0],
                             "CLAIMED")
        self.assertTrue(self.db.complete(job_id, "w1", fence, {"ok": True}))
        self.assertTrue(self.db.release_succeeded(job_id, runtime_ref="warm-ref"))
        self.assertFalse(self.db.runtime_pool_claim(job_id, "warm-ref"))
        manager._sync()
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT state FROM runtime_pool_entries")[0][0],
                             "RETIRED")

    def test_cube_pool_claim_works_for_non_default_tenant(self):
        from agentone import warm_pool
        from provider.task_ledger import tenant_context
        manager, reserved, adapter = self._ready_pool()
        try:
            with tenant_context("tenant-other"):
                job_id = self.db.enqueue(
                    "agent_turn", {"kind": "agent_turn"}, tenant="u-other")
                claimed = self.db.claim("w9", lease_seconds=60)
                self.db.start(job_id, "w9", claimed["fence_token"])
                self.assertEqual(warm_pool.claim(
                    self.db, job_id, "w9", claimed["fence_token"]), "warm-ref")
            self.assertTrue(self.db.runtime_pool_claim(job_id, "warm-ref"))
            looked_up = self.db.get_privileged(job_id)
            self.assertEqual(looked_up["tenant_id"], "tenant-other")
        finally:
            with self.db._tx(privileged=True) as con:
                con.run("DELETE FROM runtime_pool_entries")
                con.run("DELETE FROM ledger_effects WHERE job_id=:j", j=job_id)
                con.run("DELETE FROM ledger_jobs WHERE id=:j", j=job_id)

    def test_stale_claim_fence_leaves_the_guest_ready(self):
        from agentone import warm_pool
        _, reserved, _ = self._ready_pool()
        job_id, fence = self._running_job()
        with self.assertRaises(L.StaleFence):
            warm_pool.claim(self.db, job_id, "w1", fence + 1)
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT state FROM runtime_pool_entries")[0][0], "READY")
        self.assertIsNone(self.db.get(job_id)["runtime_ref"])

    def test_expired_pool_lease_cannot_be_transferred(self):
        from agentone import warm_pool
        _, reserved, _ = self._ready_pool()
        job_id, fence = self._running_job()
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET lease_until=now()-interval '1 second' WHERE id=:j",
                    j=reserved[1])
        self.assertIsNone(warm_pool.claim(self.db, job_id, "w1", fence))
        self.assertIsNone(self.db.get(job_id)["runtime_ref"])
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT state FROM runtime_pool_entries")[0][0], "RETIRING")

    def test_concurrent_pool_claim_has_one_winner(self):
        from agentone import warm_pool
        self._ready_pool()
        first, first_fence = self._running_job()
        second = self.db.enqueue("agent_turn", {"kind": "agent_turn"}, tenant="u2")
        claimed = self.db.claim("w2")
        self.db.start(second, "w2", claimed["fence_token"])
        barrier = threading.Barrier(3)
        results, errors = [], []

        def acquire(job_id, owner, fence):
            try:
                barrier.wait(timeout=5)
                results.append(warm_pool.claim(self.db, job_id, owner, fence))
            except Exception as error:
                errors.append(error)

        threads = [threading.Thread(target=acquire, args=(first, "w1", first_fence)),
                   threading.Thread(target=acquire, args=(second, "w2", claimed["fence_token"]))]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=5)
        for thread in threads:
            thread.join(timeout=10)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(results.count("warm-ref"), 1)
        self.assertEqual(results.count(None), 1)

    def test_disabling_pool_retires_unused_guest_through_release_ledger(self):
        manager, reserved, adapter = self._ready_pool()
        with mock.patch.object(worker.config, "CUBE_WARM_POOL_TARGET", 0):
            manager._sync()
        parent = self.db.get(reserved[1])
        self.assertEqual(parent["release_state"], "PENDING")
        worker.release_unreleased(self.db, self.db.list_unreleased()[0],
                                  adapter_factory=lambda kind, payload: adapter)
        manager._sync()
        adapter.delete.assert_called_once_with("warm-ref")
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT state FROM runtime_pool_entries")[0][0], "RETIRED")

    def test_unknown_pool_create_keeps_the_lease_recovery_obligation(self):
        from agentone import warm_pool
        adapter = mock.Mock()
        adapter.template_fingerprint.return_value = "fixture-template"
        adapter.create_pool.side_effect = TimeoutError("creation outcome unknown")
        manager = warm_pool.CubePoolManager(self.db, lambda kind, payload: adapter)
        with (
            mock.patch.object(worker.config, "CUBE_WARM_POOL_TARGET", 1),
            mock.patch.object(worker.config, "CUBE_POOL_TEMPLATE_FINGERPRINT", "fixture-template"),
            mock.patch.object(warm_pool.log, "exception"),
        ):
            reserved = manager._reserve()
            manager._populate(reserved)
        parent = self.db.get(reserved[1])
        self.assertEqual(parent["state"], "RUNNING")
        self.assertIsNone(parent["runtime_ref"])
        self.assertEqual(self.db.effect_state(reserved[1], "run")["state"], "PENDING")
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT state FROM runtime_pool_entries")[0][0], "RETIRING")

    def test_recovered_unstarted_pool_reservation_is_not_executed_as_customer_work(self):
        from agentone import warm_pool
        manager = warm_pool.CubePoolManager(self.db, mock.Mock())
        with mock.patch.object(worker.config, "CUBE_WARM_POOL_TARGET", 1), \
                mock.patch.object(worker.config, "CUBE_POOL_TEMPLATE_FINGERPRINT", "fixture-template"):
            reserved = manager._reserve()
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET lease_until=now()-interval '1 second' WHERE id=:j",
                    j=reserved[1])
        self.db.expire_leases()
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET updated_at=now()-interval '10 seconds' WHERE id=:j",
                    j=reserved[1])
        missing = mock.Mock()
        missing.find_by_job.return_value = None
        worker.reconcile_recovering(self.db, self.db.list_recovering()[0],
                                    adapter_factory=lambda kind, payload: missing)
        claimed = self.db.claim("ordinary")
        handler = object.__new__(worker.Worker)
        handler.worker_id, handler.ledger = "ordinary", self.db
        handler.handle(claimed)
        parent = self.db.get(reserved[1])
        self.assertEqual((parent["state"], parent["release_state"]), ("FAILED", "NONE"))
        manager._sync()
        with self.db._tx() as con:
            self.assertEqual(con.run("SELECT state FROM runtime_pool_entries")[0][0], "RETIRED")
        missing.create.assert_not_called()

    def test_old_fence_cannot_close_turn_or_product(self):
        job_id = self.db.enqueue("agent_turn", {"kind": "agent_turn"})
        claimed = self.db.claim("w1", lease_seconds=60)
        self.db.start(job_id, "w1", claimed["fence_token"])
        product = FakeProduct("SUCCEEDED")
        closed = _close_adopted_atomic(
            self.db, product, None, job_id, "ref", "w-old",
            int(claimed["fence_token"]) + 10, "turn-1")
        self.assertFalse(closed)
        self.assertEqual(product.writes, 0)
        row = self.db.get(job_id)
        self.assertEqual(row["state"], "RUNNING")
        self.assertEqual(row["owner"], "w1")

    def test_browser_cancellation_fences_completion_and_preserves_release(self):
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        self.db.record_runtime(job_id, "container", "fixture-ref", "w1", fence)
        with self.assertRaises(Exception):
            product.cancel_endpoint_turn("u1", "different-session", "t1")
        self.assertEqual(self.db.get(job_id)["state"], "RUNNING")
        self.assertTrue(product.cancel_endpoint_turn("u1", "s1", "t1"))
        self.assertFalse(product.cancel_endpoint_turn("u1", "s1", "t1"))
        self.assertEqual(self.db.get(job_id)["release_state"], "PENDING")
        self.assertEqual(product.execution_by_job(job_id)["state"], "CANCELLED")
        self.assertFalse(product.complete_turn(product.get_turn("t1"), [], "late", {}, None))
        self.assertEqual(product.get_turn("t1")["state"], "CANCELLED")

    def test_expired_configured_deadline_rejects_success_and_artifacts_before_monitor(self):
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        with self.db._tx() as con:
            con.run("""UPDATE ledger_jobs SET payload=payload || '{"hard_deadline_at":1}'::jsonb
                        WHERE id=:j""", j=job_id)
        turn = product.get_turn("t1")
        self.assertFalse(product.complete_turn(
            turn, [("late.txt", b"late", "u1/s1/late.txt")], "late", {}, None))
        self.assertEqual(product.get_turn("t1")["state"], "RUNNING")
        self.assertEqual(product.list_files("u1", "s1"), [])
        self.assertTrue(worker._close_runtime_turn(
            self.db, product, None, job_id, None, "w1", fence, "t1",
            error="configured Loop deadline exceeded", adopted=False))
        self.assertEqual(product.get_turn("t1")["state"], "FAILED")

    def test_timeout_winner_does_not_publish_staged_artifacts(self):
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        turn = product.get_turn("t1")
        staged = [("report.md", b"late", "u1/s1/staged/report.md")]
        self.assertTrue(_close_adopted_atomic(
            self.db, product, None, job_id, None, "w1", fence,
            "t1", error="adopted execution timed out"))
        self.assertFalse(product.complete_turn(turn, staged, "late", {}, None))
        self.assertEqual(product.list_files("u1", "s1"), [])
        self.assertEqual(product.list_file_versions("u1", "s1", "report.md"), [])
        self.assertEqual(product.get_session("u1", "s1")["revision"], 2)

    def test_completion_winner_publishes_artifacts_and_result(self):
        job_id, fence = self._running_job()
        product = ProductStore(self.db)
        turn = product.get_turn("t1")
        key = "u1/s1/staged/report.md"
        from provider.task_ledger import StaleFence
        with self.assertRaises(StaleFence):
            product.complete_turn(turn, [("report.md", b"stale", key)], "stale",
                                  {}, None, expected_fence=fence - 1)
        with self.assertRaises(StaleFence):
            product.finish_turn("t1", "FAILED", error="stale",
                                expected_fence=fence - 1)
        self.assertEqual(product.list_files("u1", "s1"), [])
        self.assertTrue(product.complete_turn(
            turn, [("report.md", b"done", key)], "done", {"answer": 42}, None,
            expected_fence=fence))
        self.assertFalse(product.complete_turn(
            turn, [("other.md", b"duplicate", "loser")], "dup", {}, None,
            expected_fence=fence))
        self.assertTrue(_close_adopted_atomic(
            self.db, product, None, job_id, None, "w1", fence,
            "t1", error="adopted execution timed out"))
        self.assertEqual(product.file_object_key("u1", "s1", "report.md"), key)
        self.assertEqual(product.file_object_key("u1", "s1", "report.md", 1), key)
        self.assertIsNone(product.file_object_key("another-owner", "s1", "report.md", 1))
        self.assertIsNone(product.file("u1", "s1", "other.md"))
        self.assertEqual(self.db.get(job_id)["result"]["result"], {"answer": 42})

    def test_old_worker_runtime_error_cannot_close_or_release_adopted_turn(self):
        first = worker.Worker(self.db)
        job_id = self.db.enqueue("agent_turn", {"kind": "agent_turn", "turn_id": "t1"},
                                 tenant="u1")
        self._agent_chain(job_id)
        claim = self.db.claim(first.worker_id, lease_seconds=60)
        adapter = mock.Mock()
        adapter.create.return_value = adapter.find_by_job.return_value = "live-ref"
        adapter.logs.return_value = ""

        def run_then_lose_lease(*args):
            with self.db._tx() as con:
                con.run("""UPDATE ledger_jobs SET lease_until=now()-interval '1 second'
                            WHERE id=:j""", j=job_id)
            self.assertEqual(self.db.expire_leases(), [job_id])
            recovering = self.db.list_recovering()[0]
            observation = self.db.record_observation(
                job_id, recovering["recovery_epoch"], "container", "live-ref", True)
            self.db.resolve_recovery(job_id, "adopt", observation, worker="new-owner")
            raise RuntimeError("old runtime waiter lost its connection")

        adapter.run.side_effect = run_then_lose_lease
        with mock.patch.object(worker, "get_runtime", return_value=adapter), \
                mock.patch.object(first, "_data_credentials", return_value={}):
            first.handle(claim)

        self.assertEqual(self.db.get(job_id)["owner"], "new-owner")
        self.assertEqual(first.product.get_turn("t1")["state"], "RUNNING")
        self.assertEqual(first.product.execution_by_job(job_id)["state"], "RUNNING")
        self.assertEqual(self.db.effect_state(job_id, "run")["state"], "UNKNOWN")
        adapter.delete.assert_not_called()

    def test_late_delete_cannot_remove_a_newer_active_vector(self):
        self._fact("f1", "DELETED", 2)
        current = memory_index.point_id("fact", "f1", 3)
        points = {memory_index.point_id("fact", "f1", 1)}

        def delete_side_effect(ids, name=None):
            if current not in points:
                with self.db._tx() as con:
                    con.run("""UPDATE memory_facts SET state='ACTIVE',revision=3
                                WHERE id='f1'""")
                points.add(current)
            points.difference_update(ids)

        with mock.patch.object(memory_index.ai, "delete",
                               side_effect=delete_side_effect), \
                mock.patch.object(memory_index.ai, "upsert") as upsert:
            out = memory_index.index_one(
                self.db, "fact", "f1", "u1", action="delete", revision=2)
        self.assertFalse(out["current"])
        self.assertEqual(points, {current})
        upsert.assert_not_called()

    def test_control_job_reclaims_through_worker_after_inflight_upsert(self):
        self._fact("f1", "ACTIVE", 1)
        payload = {"kind": "memory_index", "target": "fact", "id": "f1",
                   "owner_id": "u1", "action": "upsert"}
        job_id = self.db.enqueue("memory_index", payload, tenant="u1")
        first_worker, second_worker = worker.Worker(self.db), worker.Worker(self.db)
        first = self.db.claim(first_worker.worker_id, lease_seconds=60)
        points = {}

        def delayed_upsert(batch, name=None):
            if batch[0]["payload"]["revision"] == 1:
                with self.db._tx() as con:
                    con.run("""UPDATE ledger_jobs SET lease_until=now()-interval '1 second'
                                WHERE id=:j""", j=job_id)
                    con.run("""UPDATE memory_facts SET revision=2, index_state='PENDING'
                                WHERE id='f1'""")
                self.assertEqual(self.db.expire_leases(), [job_id])
                worker.reconcile_recovering(self.db, self.db.list_recovering()[0])
                self.assertEqual(self.db.get(job_id)["state"], "QUEUED")
                self.assertEqual(self.db.effect_state(job_id, "run")["state"], "UNKNOWN")
                second_worker.handle(self.db.claim(second_worker.worker_id, lease_seconds=60))
            for point in batch:
                points[point["id"]] = point

        with mock.patch.object(memory_index.ai, "upsert", side_effect=delayed_upsert), \
                mock.patch.object(memory_index.ai, "delete",
                                  side_effect=lambda ids, name=None: [points.pop(i, None) for i in ids]), \
                mock.patch.object(memory_index.ai, "embed", return_value=[[0.0]]):
            first_worker.handle(first)
        job = self.db.get(job_id)
        self.assertEqual(job["state"], "SUCCEEDED")
        self.assertEqual(job["attempts"], 2)
        self.assertTrue(job["result"]["indexed"])
        self.assertEqual(self.db.effect_state(job_id, "run")["state"], "CONFIRMED")
        indexed = points[memory_index.point_id("fact", "f1", 2)]
        stale = points[memory_index.point_id("fact", "f1", 1)]
        self.assertTrue(memory_index.hit_matches_revision(indexed, 2))
        self.assertFalse(memory_index.hit_matches_revision(stale, 2))
        with self.db._tx() as con:
            events = [r[0] for r in con.run(
                "SELECT event FROM ledger_events WHERE job_id=:j", j=job_id)]
        self.assertEqual(events.count("effect_reopened"), 1)

    def test_session_sources_only_exposes_still_visible_retrieved_versions(self):
        job_id, _ = self._running_job()
        caps = capabilities.CapabilityStore(self.db)
        visible = caps.create_document("u1", "Visible fixture", "Visible content")
        private = caps.create_document("u1", "Private fixture", "Private content",
                                       application_id="different-app")
        product = ProductStore(self.db)
        product.record_execution_event(job_id, "knowledge_sources", {"sources": [
            {"version_id": visible["version_id"], "paragraph": 1},
            {"version_id": visible["version_id"], "paragraph": 1},
            {"version_id": private["version_id"], "paragraph": 0}]})
        self.assertEqual(product.session_sources("u1", "s1"), {})
        product.finish_turn("t1", "SUCCEEDED")
        self.assertEqual(product.session_sources("u1", "s1"),
                         {"t1": [{"title": "Visible fixture", "version": 1, "paragraph": 2}]})
        self.assertEqual(product.session_sources("other", "s1"), {})
        from agentone.lifecycle import LifecycleStore
        LifecycleStore(self.db).transition("u1", "knowledge", visible["id"], "offline", "u1")
        self.assertEqual(product.session_sources("u1", "s1"), {})

    def test_knowledge_versions_route_to_distinct_embedding_spaces(self):
        from agentone import model_gateway
        caps = capabilities.CapabilityStore(self.db)
        connection_id = model_gateway.create(
            self.db, "u1", "other encoder", "ollama", model_gateway.OLLAMA_ORIGIN,
            "sample-embedding", None, model_kind="embedding", embedding_dimensions=2)["id"]
        try:
            document = caps.create_document("u1", "Vector fixture", "legacy text")
            legacy = document["version_id"]
            version = caps.update_document("u1", document["id"], "replacement text", 1,
                                           embedding_connection_id=connection_id)["version_id"]
            self.assertEqual(
                [row["embedding_connection_id"] for row in caps.list_knowledge_versions("u1", document["id"])],
                [connection_id, None])
            with self.assertRaises(model_gateway.ModelConnectionInUse):
                model_gateway.delete(self.db, "u1", connection_id)
            with self.assertRaises(model_gateway.ModelGatewayError):
                model_gateway.update(self.db, "u1", connection_id, model="other")
            with self.assertRaises(capabilities.CapabilityError):
                caps.create_document("foreign", "Invalid", "Private text",
                                     embedding_connection_id=connection_id)

            points = {}
            def upsert(batch, name=None, dimensions=None):
                self.assertTrue(all(len(point["vector"]) == dimensions for point in batch))
                points[name] = list(batch)
            def search(vector, name=None, **kwargs):
                self.assertEqual(len(vector), len(points[name][0]["vector"]))
                return {"result": [{"id": point["id"], "score": 0.9} for point in points[name]]}

            with mock.patch.object(knowledge_index.ai, "upsert", side_effect=upsert), \
                 mock.patch.object(knowledge_index.ai, "search", side_effect=search), \
                 mock.patch.object(knowledge_index.ai, "embed", return_value=[[0.0] * 1024]), \
                 mock.patch.object(model_gateway, "embed", return_value=[[0.0, 1.0]]) as external:
                for vid in (legacy, version):
                    self.assertEqual(knowledge_index.ingest(self.db, "u1", vid)["state"], "READY")
                hits = knowledge_index.search(self.db, "u1", [legacy, version], "fixture")
                self.assertEqual({hit["version_id"] for hit in hits}, {legacy, version})
                self.assertEqual(len(points), 2)
                self.assertEqual([call.args[1] for call in external.call_args_list],
                                 [["replacement text"], ["fixture"]])
            from agentone.lifecycle import LifecycleStore
            lifecycle = LifecycleStore(self.db)
            for action in ("offline", "delete"):
                lifecycle.transition("u1", "knowledge", document["id"], action, "u1")
            with mock.patch.object(knowledge_index.ai, "delete",
                                   side_effect=knowledge_index.ai.AiError(503, {})):
                with self.assertRaises(knowledge_index.ai.AiError):
                    knowledge_index.delete_document(self.db, "u1", document["id"])
            with self.db._tx() as con:
                self.assertEqual(con.run("SELECT count(*) FROM knowledge_chunks")[0][0], 2)
            with mock.patch.object(knowledge_index.ai, "delete") as delete:
                knowledge_index.delete_document(self.db, "u1", document["id"])
                self.assertEqual({call.kwargs["name"] for call in delete.call_args_list}, set(points))
            with self.db._tx() as con:
                self.assertEqual(con.run("SELECT count(*) FROM knowledge_chunks")[0][0], 0)
        finally:
            with self.db._tx() as con:
                con.run("DELETE FROM model_connections WHERE id=:i", i=connection_id)

    def test_late_knowledge_attempt_cannot_replace_published_chunks(self):
        document = capabilities.CapabilityStore(self.db).create_document(
            "u1", "Promoted document", "Useful text")
        version = document["version_id"]
        attempted = []
        live_points = set()
        newer_status = []

        def upsert(points, name=None, dimensions=None):
            ids = {point["id"] for point in points}
            attempted.append(ids)
            if len(attempted) == 1:
                newer_status.append(knowledge_index.ingest(self.db, "u1", version))
            live_points.update(ids)

        with mock.patch.object(knowledge_index.ai, "upsert", side_effect=upsert), \
                mock.patch.object(knowledge_index.ai, "delete",
                                  side_effect=lambda ids, name=None: live_points.difference_update(ids)), \
                mock.patch.object(knowledge_index.ai, "embed", return_value=[[0.0]]):
            older = knowledge_index.ingest(self.db, "u1", version)
        self.assertEqual(older["state"], "SUPERSEDED")
        self.assertEqual(newer_status[0]["state"], "READY")
        self.assertEqual(live_points, attempted[1])
        with self.db._tx() as con:
            chunks = con.run("SELECT id FROM knowledge_chunks WHERE version_id=:v", v=version)
        self.assertEqual({row[0] for row in chunks}, attempted[1])

    def test_two_replacement_candidates_cannot_both_accept(self):
        self._fact("old", "ACTIVE", 1)
        self._fact("c1", "CANDIDATE", 1, supersedes="old")
        self._fact("c2", "CANDIDATE", 1, supersedes="old")
        store = capabilities.CapabilityStore(self.db)
        results = {}

        def decide(fid):
            try:
                store.memory_fact_decide("u1", fid, "accept", "tester")
                results[fid] = "ok"
            except Exception as exc:
                results[fid] = type(exc).__name__

        threads = [threading.Thread(target=decide, args=(fid,))
                   for fid in ("c1", "c2")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(sorted(results.values()).count("ok"), 1)
        with self.db._tx() as con:
            old = con.run(
                "SELECT state,superseded_by FROM memory_facts WHERE id='old'")[0]
            candidates = dict(con.run(
                "SELECT id,state FROM memory_facts WHERE id IN ('c1','c2')"))
        self.assertEqual(old[0], "SUPERSEDED")
        self.assertIn(old[1], ("c1", "c2"))
        self.assertEqual(candidates["c1"] if old[1] == "c1" else candidates["c2"],
                         "ACTIVE")
        self.assertEqual(candidates["c2"] if old[1] == "c1" else candidates["c1"],
                         "CANDIDATE")


if __name__ == "__main__":
    unittest.main()
