"""Batch B WP1 PostgreSQL integration: applications, credentials, end-user scope.

Requires LEDGER_DSN pointing at a dedicated ``*_test`` database.
"""
import os
import sys
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone.api import Handler
from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping Batch B application tests")
class ApplicationIsolationTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.store = PlatformStore(self.db)
        self.store.init()
        self.product = ProductStore(self.db)
        self.product.init()
        self.owner = self._user("app-owner")
        self.agent = self.store.create_agent(self.owner, "app-agent",
                                              "container", {})
        self.product.save_draft(self.owner, self.agent, "configured", "container",
                                system_prompt="app test")
        version = self.product.create_version(
            self.owner, self.agent, "configured", "container", "app test")
        publication = self.product.publish(self.owner, self.agent, version["id"])
        self.deployment = self.product.deploy(
            self.owner, self.agent, publication["id"], "app-service")
        self.app_a = self.product.create_application(self.owner, "app-a")["id"]
        self.app_b = self.product.create_application(self.owner, "app-b")["id"]
        self.cred_a = self.product.issue_application_credential(
            self.owner, self.app_a, "primary")["token"]
        self.cred_b = self.product.issue_application_credential(
            self.owner, self.app_b, "primary")["token"]
        self.product.bind_application_deployment(
            self.owner, self.app_a, self.deployment["id"])
        self.product.bind_application_deployment(
            self.owner, self.app_b, self.deployment["id"])

    def tearDown(self):
        with self.db._tx() as con:
            con.run("""DELETE FROM agent_executions WHERE turn_id IN
                         (SELECT id FROM agent_turns WHERE owner_id=:o)""", o=self.owner)
            con.run("DELETE FROM agent_turns WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM session_file_versions WHERE session_id IN "
                    "(SELECT id FROM agent_sessions WHERE owner_id=:o)", o=self.owner)
            con.run("DELETE FROM session_files WHERE session_id IN "
                    "(SELECT id FROM agent_sessions WHERE owner_id=:o)", o=self.owner)
            con.run("DELETE FROM agent_sessions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM application_deployments WHERE application_id IN "
                    "(SELECT id FROM customer_applications WHERE owner_id=:o)", o=self.owner)
            con.run("DELETE FROM application_credentials WHERE application_id IN "
                    "(SELECT id FROM customer_applications WHERE owner_id=:o)", o=self.owner)
            con.run("DELETE FROM customer_applications WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM usage_events WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM audit_events WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_identities")
            con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_drafts WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM platform_agents WHERE user_id=:o", o=self.owner)
            con.run("DELETE FROM tenant_members WHERE user_id=:o", o=self.owner)
            con.run("DELETE FROM platform_users WHERE id=:o", o=self.owner)

    def _user(self, prefix):
        name = "%s-%s" % (prefix, uuid.uuid4().hex[:10])
        return self.store.create_user(name, token_hash(name), "user")

    def test_application_credential_is_bound_to_deployment(self):
        resolved = self.product.application_by_token(
            self.cred_a, self.deployment["id"])
        self.assertEqual(resolved["application_id"], self.app_a)
        self.assertEqual(resolved["owner_id"], self.owner)
        self.assertIsNone(self.product.application_by_token(
            self.cred_a, str(uuid.uuid4())))
        self.assertIsNone(self.product.application_by_token(
            "not-a-token", self.deployment["id"]))

        self.assertTrue(self.product.unbind_application_deployment(
            self.owner, self.app_a, self.deployment["id"]))
        self.assertIsNone(self.product.application_by_token(
            self.cred_a, self.deployment["id"]))
        self.assertIsNotNone(self.product.application_by_token(
            self.cred_b, self.deployment["id"]))

    def test_revocation_is_immediate(self):
        creds = self.product.list_application_credentials(self.owner, self.app_a)
        self.assertEqual(len(creds), 1)
        self.assertTrue(self.product.revoke_application_credential(
            self.owner, self.app_a, creds[0]["id"]))
        self.assertIsNone(self.product.application_by_token(
            self.cred_a, self.deployment["id"]))

    def test_end_user_sessions_are_isolated(self):
        a1 = self.product.create_session(
            self.owner, self.deployment["id"], "a1",
            application_id=self.app_a, end_user_id="user-1")
        a2 = self.product.create_session(
            self.owner, self.deployment["id"], "a2",
            application_id=self.app_a, end_user_id="user-2")
        b1 = self.product.create_session(
            self.owner, self.deployment["id"], "b1",
            application_id=self.app_b, end_user_id="user-1")

        self.assertIsNotNone(self.product.get_endpoint_session(
            self.owner, a1["id"], self.app_a, "user-1"))
        self.assertIsNone(self.product.get_endpoint_session(
            self.owner, a1["id"], self.app_a, "user-2"))
        self.assertIsNone(self.product.get_endpoint_session(
            self.owner, a1["id"], self.app_b, "user-1"))
        self.assertIsNone(self.product.get_endpoint_session(
            self.owner, a1["id"], None, None))
        self.assertIsNotNone(self.product.get_endpoint_session(
            self.owner, b1["id"], self.app_b, "user-1"))

        turn = self.product.create_turn(self.owner, a1["id"], "hello")
        self.assertEqual(self.product.get_turn(turn["id"])["application_id"],
                         self.app_a)
        self.assertEqual(self.product.get_turn(turn["id"])["end_user_id"], "user-1")
        self.assertEqual(self.product.create_execution(
            turn, "job-b1", "container", self.product.get_session(
                self.owner, a1["id"])["version_id"]), self.product.execution_by_job(
                    "job-b1")["id"])

    def test_workspace_prefix_separates_apps_and_users(self):
        handler = object.__new__(Handler)
        legacy = handler._session_prefix("agent", "session")
        a1 = handler._session_prefix("agent", "session", "app-a", "user-1")
        b1 = handler._session_prefix("agent", "session", "app-b", "user-1")
        self.assertEqual(legacy, "agents/agent/sessions/session")
        self.assertEqual(a1, "apps/app-a/users/user-1/agents/agent/sessions/session")
        self.assertNotEqual(a1, b1)

    def test_application_is_owner_scoped(self):
        other = self._user("other")
        with self.assertRaises(ProductError):
            self.product.create_application(self.owner, "")
        self.assertIsNone(self.product.get_application(other, self.app_a))
        with self.assertRaises(ProductError):
            self.product.bind_application_deployment(
                other, self.app_a, self.deployment["id"])
