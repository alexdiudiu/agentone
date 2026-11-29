"""Batch B WP2 PostgreSQL integration: Memory, Skills, Knowledge, fixed MCP."""
import os
import sys
import unittest
import uuid
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone.capabilities import CapabilityError, CapabilityStore, MCP_SERVICE
from agentone.store import PlatformStore, token_hash
from agentone.product import ProductStore
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping Batch B capability tests")
class CapabilityTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.store = PlatformStore(self.db)
        self.store.init()
        ProductStore(self.db).init()
        self.caps = CapabilityStore(self.db)
        self.caps.init()
        self.owner = self._user("cap-owner")
        self.other = self._user("cap-other")
        self.app = "app-" + uuid.uuid4().hex[:8]
        self.agent = "agent-" + uuid.uuid4().hex[:8]
        self.session = "session-" + uuid.uuid4().hex[:8]

    def tearDown(self):
        with self.db._tx() as con:
            for owner in (self.owner, self.other):
                con.run("DELETE FROM mcp_calls WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM memory_items WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM knowledge_versions WHERE document_id IN "
                        "(SELECT id FROM knowledge_documents WHERE owner_id=:o)", o=owner)
                con.run("DELETE FROM knowledge_documents WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM skill_versions WHERE skill_id IN "
                        "(SELECT id FROM skills WHERE owner_id=:o)", o=owner)
                con.run("DELETE FROM skills WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM audit_events WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM platform_users WHERE id=:o", o=owner)

    def _user(self, prefix):
        name = "%s-%s" % (prefix, uuid.uuid4().hex[:10])
        return self.store.create_user(name, token_hash(name), "user")

    def _ctx(self, user="user-1", app=None, session=None, scope_agent=None):
        return {'owner_id': self.owner, 'application_id': app or self.app,
                'end_user_id': user, 'agent_id': scope_agent or self.agent,
                'session_id': session or self.session,
                'turn_id': 'turn-1', 'execution_id': 'job-1'}

    def test_skills_versions_and_normalization(self):
        skill = self.caps.create_skill(self.owner, "analyst", "Use exact facts.")
        first = self.caps.publish_skill(self.owner, skill["id"])
        self.assertTrue(first["id"])
        updated = self.caps.update_skill(self.owner, skill["id"],
                                         "Use exact facts and cite.", 1)
        self.assertEqual(updated["revision"], 2)
        second = self.caps.publish_skill(self.owner, skill["id"])
        self.assertNotEqual(first["id"], second["id"])
        caps = self.caps.normalize(self.owner, {
            "memory": {"session": True, "long_term": False},
            "skill_version_ids": [first["id"], second["id"]],
            "knowledge_version_ids": [],
            "mcp": {"service": MCP_SERVICE, "tools": ["runtime_info"]},
        })
        self.assertEqual(len(caps["skill_version_ids"]), 2)
        self.assertEqual(caps["mcp"]["tools"], ["runtime_info"])
        tool_caps = self.caps.normalize(self.owner, {"tools": {"code": True}})
        self.assertTrue(tool_caps["tools"]["code"])
        default_caps = self.caps.normalize(self.owner, {})
        self.assertFalse(default_caps["tools"]["code"])
        with self.assertRaises(CapabilityError):
            self.caps.normalize(self.other, {"skill_version_ids": [first["id"]]})
        with self.assertRaises(CapabilityError):
            self.caps.update_skill(self.owner, skill["id"], "stale", 1)

    def test_knowledge_visibility_and_search(self):
        shared = self.caps.create_document(
            self.owner, "Shared policy", "Refunds need approval.\n\nVIP refunds need manager approval.",
            application_id=self.app)
        private = self.caps.create_document(
            self.owner, "Private note", "Alice private order 42.",
            application_id=self.app, end_user_id="alice")
        other_private = self.caps.create_document(
            self.owner, "Bob note", "Bob private order 43.",
            application_id=self.app, end_user_id="bob")
        caps = self.caps.normalize(self.owner, {
            "knowledge_version_ids": [shared["version_id"],
                                      private["version_id"],
                                      other_private["version_id"]]})
        self.assertEqual(len(caps["knowledge_version_ids"]), 3)
        hits = self.caps.search_knowledge(
            self.owner, caps["knowledge_version_ids"], "approval",
            self.app, "alice")
        self.assertTrue(hits)
        self.assertTrue(all("citation_sha256" in hit for hit in hits))
        alice_hits = self.caps.search_knowledge(
            self.owner, caps["knowledge_version_ids"], "private",
            self.app, "alice")
        self.assertEqual([hit["title"] for hit in alice_hits], ["Private note"])
        bob_hits = self.caps.search_knowledge(
            self.owner, caps["knowledge_version_ids"], "private",
            self.app, "bob")
        self.assertEqual([hit["title"] for hit in bob_hits], ["Bob note"])
        cross = self.caps.search_knowledge(
            self.owner, caps["knowledge_version_ids"], "private",
            "another-app", "alice")
        self.assertEqual(cross, [])
        from agentone.lifecycle import LifecycleStore
        from agentone.product import ProductStore
        ProductStore(self.db).init()
        LifecycleStore(self.db).transition(self.owner, 'knowledge', private['id'], 'offline', self.owner)
        self.assertTrue(self.caps.delete_document(self.owner, private["id"]))
        with self.db._tx() as con:
            jobs = con.run(
                "SELECT kind,state FROM ledger_jobs WHERE tenant=:owner AND idempotency_key=:key",
                owner=self.owner, key="kb-delete:" + private["id"])
        self.assertEqual([tuple(job) for job in jobs], [("knowledge_ingest", "QUEUED")])
        self.assertEqual(self.caps.search_knowledge(
            self.owner, caps["knowledge_version_ids"], "private",
            self.app, "alice"), [])

    def test_memory_scope_cas_and_isolation(self):
        ctx = self._ctx(user="alice")
        first = self.caps.memory_put(ctx, "session", "pref", "short")
        self.assertEqual(first["revision"], 1)
        self.assertEqual(self.caps.memory_get(ctx, "session", "pref")["value"], "short")
        with self.assertRaises(CapabilityError):
            self.caps.memory_put(ctx, "session", "pref", "new")
        second = self.caps.memory_put(ctx, "session", "pref", "new",
                                      expected_revision=1)
        self.assertEqual(second["revision"], 2)
        longterm = self.caps.memory_put(ctx, "long_term", "pref", "long")
        self.assertEqual(longterm["scope"], "long_term")
        self.assertEqual(self.caps.memory_get(
            self._ctx(user="bob"), "long_term", "pref"), None)
        self.assertEqual(self.caps.memory_get(
            self._ctx(user="alice", session="other-session"), "session", "pref"),
            None)
        self.assertTrue(self.caps.memory_delete(ctx, "session", "pref",
                                                expected_revision=2))
        self.assertIsNone(self.caps.memory_get(ctx, "session", "pref"))
        self.assertEqual(self.caps.memory_list(ctx, "long_term")[0]["key"], "pref")

    def test_memory_write_and_index_job_roll_back_together(self):
        ctx = self._ctx(user="alice")
        original = self.caps.memory_put(ctx, "session", "pref", "old")
        enqueue = self.db.enqueue

        def enqueue_then_fail(*args, **kwargs):
            enqueue(*args, **kwargs)
            raise RuntimeError("injected failure after ledger insert")

        with patch.object(self.db, "enqueue", side_effect=enqueue_then_fail):
            with self.assertRaisesRegex(RuntimeError, "injected failure"):
                self.caps.memory_put(ctx, "session", "pref", "new",
                                     expected_revision=1)

        current = self.caps.memory_get(ctx, "session", "pref")
        self.assertEqual((current["value"], current["revision"]), ("old", 1))
        with self.db._tx() as con:
            jobs = con.run(
                """SELECT idempotency_key FROM ledger_jobs
                    WHERE tenant=:owner AND kind='memory_index'""",
                owner=self.owner)
        self.assertEqual([row[0] for row in jobs],
                         ["mem-index:item:" + original["id"] + ":1:upsert"])

    def test_memory_reconciliation_repairs_missing_and_failed_jobs(self):
        from agentone import memory_index

        item = self.caps.memory_put(self._ctx(user="alice"), "session", "repair", "value")
        with self.db._tx() as con:
            con.run("DELETE FROM ledger_jobs WHERE tenant=:o AND kind='memory_index'",
                    o=self.owner)
        memory_index.reconcile_pending(self.db)
        memory_index.reconcile_pending(self.db)
        with self.db._tx() as con:
            rows = con.run(
                """SELECT id FROM ledger_jobs WHERE tenant=:o
                    AND kind='memory_index' AND payload->>'id'=:i""",
                o=self.owner, i=item["id"])
            self.assertEqual(len(rows), 1)
            con.run("UPDATE ledger_jobs SET state='FAILED' WHERE id=:i", i=rows[0][0])
        memory_index.reconcile_pending(self.db)
        with self.db._tx() as con:
            rows = con.run(
                """SELECT state FROM ledger_jobs WHERE tenant=:o
                    AND kind='memory_index' AND payload->>'id'=:i ORDER BY state""",
                o=self.owner, i=item["id"])
        self.assertEqual([row[0] for row in rows], ["FAILED", "QUEUED"])

    def test_fixed_mcp_really_calls_server(self):
        result = self.caps.mcp_call(self._ctx(), "runtime_info",
                                    {"kind": "container"})
        self.assertEqual(result["tool"], "runtime_info")
        self.assertEqual(result["result"]["kind"], "container")
        with self.db._tx() as con:
            rows = con.run("SELECT state FROM mcp_calls WHERE id=:i",
                           i=result["call_id"])
            self.assertEqual(rows[0][0], "SUCCEEDED")
        with self.assertRaises(CapabilityError):
            self.caps.mcp_call(self._ctx(), "not_a_tool", {})
