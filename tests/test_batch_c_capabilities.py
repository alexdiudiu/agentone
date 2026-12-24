"""Batch B WP2 PostgreSQL integration: Memory, Skills, Knowledge, fixed MCP."""
import base64
import os
import sys
import unittest
import uuid
from unittest import mock
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone import config
from agentone.capabilities import CapabilityError, CapabilityStore, MCP_SERVICE
from agentone.store import PlatformStore, token_hash
from agentone.product import ProductError, ProductStore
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
        self.product = ProductStore(self.db)
        self.product.init()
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
                con.run("DELETE FROM mcp_servers WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM memory_items WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM knowledge_ingestions WHERE version_id IN "
                        "(SELECT v.id FROM knowledge_versions v JOIN knowledge_documents d "
                        "ON d.id=v.document_id WHERE d.owner_id=:o)", o=owner)
                con.run("DELETE FROM knowledge_chunks WHERE version_id IN "
                        "(SELECT v.id FROM knowledge_versions v JOIN knowledge_documents d "
                        "ON d.id=v.document_id WHERE d.owner_id=:o)", o=owner)
                con.run("DELETE FROM knowledge_versions WHERE document_id IN "
                        "(SELECT id FROM knowledge_documents WHERE owner_id=:o)", o=owner)
                con.run("DELETE FROM knowledge_documents WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM knowledge_bases WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM skill_versions WHERE skill_id IN "
                        "(SELECT id FROM skills WHERE owner_id=:o)", o=owner)
                con.run("DELETE FROM agent_drafts WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM platform_agents WHERE user_id=:o", o=owner)
                con.run("DELETE FROM skills WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM audit_events WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM tenant_members WHERE user_id=:o", o=owner)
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

    def test_mcp_external_approval_binding_and_ticket(self):
        caps = self.caps.normalize(self.owner, {
            "approval": {"tools": {"mcp_external": True}},
            "mcp": {}})
        self.assertTrue(caps["approval"]["tools"]["mcp_external"])
        approval = self.product.create_tool_approval(
            self.owner, "job-v53-approval", "mcp",
            {"server": "docs", "tool": "lookup", "args_sha256": "abc"})
        self.assertEqual(approval["state"], "PENDING")
        decided = self.product.decide_tool_approval(
            self.owner, approval["id"], "approve", self.owner)
        self.assertEqual(decided["state"], "APPROVED")

    def test_quota_overrides_and_ops_overview(self):
        self.product.set_quotas(self.owner, {"agents": 2,
                                             "turns_per_session": 3})
        quotas = self.product.get_quotas(self.owner)
        agent_item = next(item for item in quotas["items"]
                          if item["key"] == "agents")
        self.assertEqual(agent_item["limit"], 2)
        self.assertTrue(agent_item["override"])
        with self.assertRaises(ProductError):
            self.product.set_quotas(self.owner, {"agents": 99999})
        with self.db._tx() as con:
            suffix = uuid.uuid4().hex[:8]
            for name in ("qa1-" + suffix, "qa2-" + suffix):
                con.run("""INSERT INTO platform_agents(id,user_id,name,runtime_kind)
                           VALUES(:i,:o,:n,'container')""",
                        i=name, o=self.owner, n=name)
        self.assertFalse(self.product.check_quota(self.owner, "agents", 1))
        self.assertTrue(self.product.check_quota(self.owner, "agents", 0))
        overview = self.product.ops_overview(self.owner)
        self.assertIn("jobs", overview)
        self.assertIn("failed", overview)

    @patch.object(config, "MODEL_KEK", "fixture-only-key-encryption")
    def test_notification_channels(self):
        with mock.patch("agentone.mcp_external.validate_url",
                        side_effect=lambda url: url), \
                mock.patch.object(self.product, "_notification_post",
                                  return_value=True):
            channel = self.product.create_notification(
                self.owner, "https://hooks.example.com/agentone",
                events=["approval", "turn_failed"], secret="s3cret")
            self.assertTrue(channel["has_secret"])
            self.assertEqual(self.product.test_notification(
                self.owner, channel["id"])["delivered"], True)
            self.assertGreaterEqual(self.product.notify_event(
                self.owner, "approval", {"approval_id": "a1"}), 1)
            self.assertEqual(len(self.product.list_notifications(self.owner)), 1)
            self.product.delete_notification(self.owner, channel["id"])
            self.assertEqual(self.product.list_notifications(self.owner), [])

    @patch.object(config, "MODEL_KEK", "fixture-only-key-encryption")
    def test_external_mcp_server_catalog_binding_and_call(self):
        with mock.patch.object(config, "MCP_EXTERNAL_ENABLED", True), \
                mock.patch("agentone.mcp_external.validate_url",
                           side_effect=lambda url: url):
            server = self.caps.create_mcp_server(
                self.owner, "docs", "https://mcp.example.com",
                headers={"Authorization": "Bearer secret"})
        self.assertTrue(server["has_auth"])
        self.assertNotIn("secret", str(server))
        tools = [{"name": "lookup", "description": "d",
                  "input_schema": {"type": "object", "properties": {}}}]
        with mock.patch("agentone.mcp_external.fetch_catalog",
                        return_value=tools):
            refreshed = self.caps.refresh_mcp_server(self.owner, server["id"])
        self.assertEqual([item["name"] for item in refreshed["tools"]],
                         ["lookup"])
        caps = self.caps.normalize(self.owner, {"mcp_external": [
            {"server_id": server["id"], "tools": ["lookup"]}]})
        self.assertEqual(caps["mcp_external"][0]["name"], "docs")
        context = self.caps.runtime_context(self.owner, caps)
        self.assertEqual(context["mcp_external"][0]["tools"][0]["name"],
                         "lookup")
        with mock.patch("agentone.mcp_external.call_tool",
                        return_value={"content": [{"type": "text",
                                                   "text": "ok"}]}), \
                mock.patch("agentone.config.MCP_EXTERNAL_ENABLED", True):
            result = self.caps.mcp_external_call(
                self.owner, server["id"], "lookup", {"q": "x"})
        self.assertEqual(result["server"], "docs")
        with mock.patch("agentone.config.MCP_EXTERNAL_ENABLED", True), \
                self.assertRaises(CapabilityError):
            self.caps.mcp_external_call(
                self.owner, server["id"], "not-a-tool", {})
        with self.db._tx() as con:
            con.run("""INSERT INTO platform_agents(id,user_id,name,runtime_kind)
                       VALUES('mcp-agent',:o,'mcp agent','container')
                       ON CONFLICT (id) DO NOTHING""", o=self.owner)
            con.run("""INSERT INTO agent_drafts(id,agent_id,owner_id,mode,
                             runtime_kind,capabilities)
                       VALUES('mcp-draft','mcp-agent',:o,'configured','container',
                              jsonb_build_object('mcp_external',
                                jsonb_build_array(jsonb_build_object(
                                  'server_id', CAST(:s AS text),
                                  'name','docs',
                                  'tools', jsonb_build_array('lookup')))))
                       ON CONFLICT (agent_id) DO UPDATE
                         SET capabilities=EXCLUDED.capabilities""",
                    o=self.owner, s=server["id"])
        self.caps.set_mcp_server_state(self.owner, server["id"], "offline")
        with self.assertRaisesRegex(CapabilityError, "still bound"):
            self.caps.set_mcp_server_state(self.owner, server["id"], "delete")
        with self.db._tx() as con:
            con.run("DELETE FROM agent_drafts WHERE agent_id='mcp-agent'")
        deleted = self.caps.set_mcp_server_state(
            self.owner, server["id"], "delete")
        self.assertEqual(deleted["state"], "DELETED")

    def test_skill_package_versions_diff_usage_and_test(self):
        files = [{"path": "scripts/run.py",
                  "content_b64": base64.b64encode(b"print(1)").decode()}]
        parameters = {"type": "object", "required": ["amount"],
                      "properties": {"amount": {"type": "number"},
                                     "currency": {"type": "string",
                                                  "enum": ["CNY", "USD"]}}}
        created = self.caps.create_skill_package(
            self.owner, "expense-audit", "audit expenses",
            "Step 1: check the amount.", parameters, files)
        detail = self.caps.skill_package_detail(self.owner, created["version_id"])
        self.assertEqual(detail["files"][0]["path"], "scripts/run.py")
        self.assertEqual(detail["checksum"], created["checksum"])
        self.assertEqual(detail["parameters"]["required"], ["amount"])
        second = self.caps.create_skill_version_package(
            self.owner, created["id"], "Step 2: check the amount twice.", {}, [])
        self.assertEqual(second["seq"], 2)
        diff = self.caps.skill_diff(self.owner, second["version_id"])
        self.assertEqual(diff["files_removed"], ["scripts/run.py"])
        self.assertTrue(any('Step 2' in line for line in diff["instructions"]))
        self.assertTrue(self.caps.test_skill_package(
            self.owner, created["version_id"],
            {"amount": 5, "currency": "CNY"})["ok"])
        bad = self.caps.test_skill_package(
            self.owner, created["version_id"], {"currency": "EUR"})
        self.assertFalse(bad["ok"])
        suffix = uuid.uuid4().hex[:8]
        agent_id = "sk-agent-" + suffix
        draft_id = "sk-draft-" + suffix
        with self.db._tx() as con:
            con.run("""INSERT INTO platform_agents(id,user_id,name,runtime_kind)
                       VALUES(:a,:o,'skill agent','container')""",
                    a=agent_id, o=self.owner)
            con.run("""INSERT INTO agent_drafts(id,agent_id,owner_id,mode,
                             runtime_kind,capabilities)
                       VALUES(:d,:a,:o,'configured','container',
                              jsonb_build_object('skill_version_ids',
                                                 jsonb_build_array(CAST(:v AS text))))""",
                    d=draft_id, a=agent_id, o=self.owner,
                    v=created["version_id"])
        usage = self.caps.skill_usage(self.owner, created["version_id"])
        self.assertTrue(any(item["kind"] == "draft" for item in usage))
        with self.assertRaises(CapabilityError):
            self.caps.create_skill_package(
                self.owner, "bad-path", "", "x", {}, [
                    {"path": "../escape", "content_b64": "eA=="}])

    def test_knowledge_base_upload_versions_and_search(self):
        from unittest import mock as _mock
        with _mock.patch.object(self.caps, "_enqueue_knowledge_ingest", return_value=None):
            base = self.caps.create_base(self.owner, "handbook",
                                         chunk_size=400, chunk_overlap=50)
            self.assertEqual(base["chunk_size"], 400)
            first = self.caps.create_document_upload(
                self.owner, base["id"], "guide.md", "text/markdown",
                "# 差旅\n\n酒店上限 500 元。\n\n餐费上限 100 元。".encode(),
                "knowledge/test/guide.md")
            self.assertEqual(first["parser"], "markdown")
            detail = self.caps.document_detail(self.owner, first["id"])
            self.assertEqual(detail["source_type"], "markdown")
            self.assertEqual(detail["versions"][0]["chunk_size"], 400)
            second = self.caps.update_document_upload(
                self.owner, first["id"], "guide.md", "text/markdown",
                "酒店上限 800 元。".encode(), "knowledge/test/guide2.md")
            self.assertEqual(second["seq"], 2)
            docs = self.caps.list_documents(self.owner, base["id"])
            self.assertEqual(len(docs), 1)
            self.assertEqual(docs[0]["version_seq"], 2)
            hits = self.caps.search_debug(self.owner, "酒店上限",
                                          base_ids=[base["id"]])
            self.assertTrue(hits)
            self.assertIn("800", hits[0]["excerpt"])
            source = self.caps.document_source(self.owner, first["id"])
            self.assertEqual(source["object_key"], "knowledge/test/guide2.md")
            with self.assertRaises(CapabilityError):
                self.caps.delete_base(self.owner, base["id"])

    def test_legacy_text_document_uses_default_base(self):
        from unittest import mock as _mock
        with _mock.patch.object(self.caps, "_enqueue_knowledge_ingest", return_value=None):
            result = self.caps.create_document(self.owner, "legacy",
                                               "第一段\n\n第二段")
        self.assertTrue(result["base_id"].startswith("kb-default-" + self.owner))
        bases = self.caps.list_bases(self.owner)
        self.assertTrue(any(b["id"] == result["base_id"] for b in bases))

    def test_chunk_settings_are_validated(self):
        with self.assertRaises(CapabilityError):
            self.caps.create_base(self.owner, "bad", chunk_size=10)
        with self.assertRaises(CapabilityError):
            self.caps.create_base(self.owner, "bad", chunk_size=400,
                                  chunk_overlap=300)
