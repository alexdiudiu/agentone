"""PostgreSQL concurrency regressions for v42 review blockers.

Requires LEDGER_DSN pointing at a dedicated ``*_test`` database and no
external Qdrant/embedder (those calls are mocked).
"""

import os
import threading
import time
import unittest
from unittest import mock

from provider import task_ledger as L
from agentone import capabilities, knowledge_index, memory_index, worker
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


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping concurrency tests")
class V42ConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        from agentone.store import PlatformStore
        from agentone.product import ProductStore
        PlatformStore(cls.db).init()
        ProductStore(cls.db).init()
        capabilities.CapabilityStore(cls.db).init()

    def setUp(self):
        with self.db._tx() as con:
            for table in ("memory_facts", "memory_fact_changes", "memory_items",
                          "memory_events", "agent_execution_events",
                          "knowledge_chunks", "knowledge_ingestions",
                          "knowledge_versions", "knowledge_documents",
                          "agent_executions", "agent_turns", "session_files",
                          "session_file_versions", "agent_sessions",
                          "agent_service_revisions", "agent_deployments",
                          "agent_publications", "agent_versions", "agent_drafts",
                          "platform_agents"):
                con.run("DELETE FROM %s" % table)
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
            self.db, None, job_id, None, "w1", fence, "t1",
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
        self.assertTrue(product.complete_turn(
            turn, [("report.md", b"done", key)], "done", {"answer": 42}, None))
        self.assertFalse(product.complete_turn(
            turn, [("other.md", b"duplicate", "loser")], "dup", {}, None))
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
                                  side_effect=lambda ids: [points.pop(i, None) for i in ids]), \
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
