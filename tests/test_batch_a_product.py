"""PostgreSQL integration checks for the Batch A product layer.

Requires LEDGER_DSN pointing at a dedicated ``*_test`` database.  Skipped when
unset, matching the existing ledger/VPC suites.
"""
import os
import unittest
import uuid

from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping Batch A product tests")
class BatchAProductTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.store = PlatformStore(self.db)
        self.store.init()
        self.product = ProductStore(self.db)
        self.product.init()
        self.owner = self._user("dev")
        self.other = self._user("other")
        self.agent = self.store.create_agent(
            self.owner, "csv-analyst", "container", {})

    def tearDown(self):
        with self.db._tx() as con:
            for owner in (self.owner, self.other):
                con.run("""DELETE FROM agent_executions WHERE turn_id IN
                             (SELECT id FROM agent_turns WHERE owner_id=:o)""", o=owner)
                con.run("""DELETE FROM agent_turns WHERE owner_id=:o""", o=owner)
                con.run("""DELETE FROM session_file_versions WHERE session_id IN
                             (SELECT id FROM agent_sessions WHERE owner_id=:o)""", o=owner)
                con.run("""DELETE FROM session_files WHERE session_id IN
                             (SELECT id FROM agent_sessions WHERE owner_id=:o)""", o=owner)
                con.run("DELETE FROM agent_sessions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_drafts WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM model_connections WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM usage_events WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM audit_events WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM platform_agents WHERE user_id=:o", o=owner)
                con.run("DELETE FROM platform_users WHERE id=:o", o=owner)

    # ------------------------------------------------------------- helpers
    def _user(self, prefix):
        name = "%s-%s" % (prefix, uuid.uuid4().hex[:10])
        return self.store.create_user(name, token_hash(name), "user")

    def _published(self, owner=None, agent=None, prompt="analyze", runtime="container"):
        owner = owner or self.owner
        agent = agent or self.agent
        self.product.save_draft(owner, agent, "configured", runtime,
                                system_prompt=prompt)
        version = self.product.create_version(
            owner, agent, "configured", runtime, prompt)
        publication = self.product.publish(owner, agent, version["id"])
        return version, publication

    # --------------------------------------------------------------- tests
    def test_owner_isolation_for_drafts_and_versions(self):
        self.product.save_draft(self.owner, self.agent, "configured", "container",
                                system_prompt="private prompt")
        self.assertIsNone(self.product.get_draft(self.other, self.agent))
        with self.assertRaises(ProductError):
            self.product.save_draft(self.other, self.agent, "configured",
                                    "container", system_prompt="overwrite")
        with self.assertRaises(ProductError):
            self.product.create_version(self.other, self.agent, "configured",
                                        "container", "overwrite")

    def test_session_is_pinned_when_deployment_switches(self):
        v1, p1 = self._published()
        dep = self.product.deploy(self.owner, self.agent, p1["id"], "service")
        first = self.product.create_session(self.owner, dep["id"], "first")
        self.assertEqual(first["version_id"], v1["id"])

        v2, p2 = self._published(prompt="analyze v2")
        self.assertEqual(self.product.switch_deployment(
            self.owner, dep["id"], p2["id"])["version_id"], v2["id"])
        second = self.product.create_session(self.owner, dep["id"], "second")
        self.assertEqual(second["version_id"], v2["id"])
        self.assertEqual(self.product.get_session(
            self.owner, first["id"])["version_id"], v1["id"])

    def test_turn_is_serial_and_terminal_state_sticks(self):
        _, pub = self._published()
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service")
        session = self.product.create_session(self.owner, dep["id"])
        first = self.product.create_turn(self.owner, session["id"], "first")
        with self.assertRaises(ProductError):
            self.product.create_turn(self.owner, session["id"], "second")
        self.assertEqual(len(self.product.active_turns(
            self.owner, session["id"])), 1)
        self.assertTrue(self.product.finish_turn(first["id"], "SUCCEEDED",
                                                 assistant_message="ok"))
        self.assertFalse(self.product.finish_turn(first["id"], "FAILED"))
        self.assertEqual(
            self.product.get_turn(first["id"])["assistant_message"], "ok")
        self.assertEqual(self.product.active_turns(
            self.owner, session["id"]), [])

    def test_workspace_is_owner_scoped_and_versioned(self):
        _, pub = self._published()
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service")
        session = self.product.create_session(self.owner, dep["id"])
        first = self.product.commit_file(self.owner, session["id"], "report.md",
                                         b"# report\n", artifact=True)
        self.assertEqual(first["version"], 1)
        same = self.product.commit_file(self.owner, session["id"], "report.md",
                                        b"# report\n", artifact=True)
        self.assertTrue(same.get("unchanged"))
        second = self.product.commit_file(self.owner, session["id"], "report.md",
                                          b"# report v2\n", artifact=True)
        self.assertEqual(second["version"], 2)
        versions = self.product.list_file_versions(
            self.owner, session["id"], "report.md")
        self.assertEqual([item["version"] for item in versions], [2, 1])
        self.assertEqual(self.product.file_version(
            self.owner, session["id"], "report.md", 1)["bytes"], 9)
        self.assertTrue(self.product.file(self.owner, session["id"], "report.md"))
        self.assertIsNone(self.product.file(self.other, session["id"], "report.md"))
        self.assertEqual(self.product.list_files(self.other, session["id"]), [])
        self.assertTrue(self.product.delete_file(self.owner, session["id"], "report.md"))
        self.assertEqual(self.product.list_files(self.owner, session["id"]), [])
        self.assertEqual(len(self.product.list_file_versions(
            self.owner, session["id"], "report.md")), 2)

    def test_endpoint_token_is_hashed_and_scoped(self):
        _, pub = self._published()
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service")
        self.assertTrue(dep["endpoint_token"])
        self.assertIsNotNone(self.product.deployment_by_token(
            dep["id"], dep["endpoint_token"]))
        self.assertIsNone(self.product.deployment_by_token(
            dep["id"], "not-the-token"))

    def test_execution_is_idempotent_per_job(self):
        v, pub = self._published()
        dep = self.product.deploy(self.owner, self.agent, pub["id"], "service")
        session = self.product.create_session(self.owner, dep["id"])
        turn = self.product.create_turn(self.owner, session["id"], "hello")
        first = self.product.create_execution(turn, "job-1", "container", v["id"])
        second = self.product.create_execution(turn, "job-1", "container", v["id"])
        self.assertEqual(first, second)
        self.assertEqual(self.product.execution_by_job("job-1")["turn_id"],
                         turn["id"])
        self.product.update_execution("job-1", model_calls=1, input_tokens=3,
                                      output_tokens=5)
        execution = self.product.execution_by_job("job-1")
        self.assertEqual((execution["model_calls"], execution["input_tokens"],
                          execution["output_tokens"]), (1, 3, 5))
