"""PostgreSQL checks for stable agent identity and short-lived claims."""
import os
import unittest
import uuid

from agentone import workload_token
from agentone.product import ProductStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping identity tests")
class AgentIdentityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Ledger(DSN)
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()

    def setUp(self):
        name = "id-" + uuid.uuid4().hex[:10]
        self.owner = self.store.create_user(name, token_hash(name), "user")
        self.agent = self.store.create_agent(
            self.owner, "id-agent-" + uuid.uuid4().hex[:8],
            "container", {})

    def tearDown(self):
        with self.db._tx() as con:
            con.run("DELETE FROM agent_sessions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM session_stores WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_identities WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM platform_agents WHERE user_id=:o", o=self.owner)
            con.run("DELETE FROM tenant_members WHERE user_id=:o", o=self.owner)
            con.run("DELETE FROM platform_users WHERE id=:o", o=self.owner)

    def test_identity_lifecycle_and_session_binding(self):
        version = self.product.create_version(
            self.owner, self.agent, "configured", "container", "identity test")
        publication = self.product.publish(self.owner, self.agent, version["id"])
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "id-svc")
        identity = self.product.get_identity(self.owner, service["id"])
        self.assertEqual(identity["id"], service["identity_id"])
        self.assertEqual(identity["state"], "ACTIVE")
        self.assertIn("model", identity["scopes"])
        session = self.product.create_session(self.owner, service["id"], "one")
        self.assertEqual(session["identity_id"], identity["id"])

        self.product.set_identity_state(self.owner, service["id"], "disable")
        self.assertFalse(self.product.identity_active(identity["id"]))
        self.product.set_identity_state(self.owner, service["id"], "restore")
        self.assertTrue(self.product.identity_active(identity["id"]))

    def test_legacy_service_can_backfill_identity(self):
        version = self.product.create_version(
            self.owner, self.agent, "configured", "container", "identity test")
        publication = self.product.publish(self.owner, self.agent, version["id"])
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "legacy-svc")
        with self.db._tx() as con:
            con.run("DELETE FROM agent_identities WHERE deployment_id=:d",
                    d=service["id"])
            con.run("UPDATE agent_deployments SET identity_id=NULL WHERE id=:d",
                    d=service["id"])
        identity = self.product.ensure_identity(self.owner, service["id"])
        self.assertEqual(identity["id"], "idv-" + service["id"])
        self.assertEqual(identity["state"], "ACTIVE")

    def test_short_lived_token_carries_identity(self):
        token = workload_token.issue(
            "test-key", self.owner, self.agent, "job-1",
            identity_id="idv-demo", service_id="svc-demo",
            scopes=["model", "mcp"])
        claims = workload_token.verify("test-key", token)
        self.assertEqual(claims["sid"], "idv-demo")
        self.assertEqual(claims["svc"], "svc-demo")
        self.assertEqual(claims["sc"], ["model", "mcp"])


if __name__ == "__main__":
    unittest.main()
