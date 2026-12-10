"""Service revision persistence tests (PostgreSQL)."""
import os
import unittest

from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping service revision tests")
class ServiceRevisionTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.store = PlatformStore(self.db)
        self.store.init()
        self.product = ProductStore(self.db)
        self.product.init()
        self.owner = self._user("rev-owner")
        self.other = self._user("rev-other")
        self.agent = self.store.create_agent(
            self.owner, "rev-agent", "container", {})
        self.publications = []
        for seq, prompt in ((1, "v1"), (2, "v2")):
            self.product.save_draft(self.owner, self.agent, "configured",
                                    "container", system_prompt=prompt)
            version = self.product.create_version(
                self.owner, self.agent, "configured", "container", prompt)
            self.publications.append(
                self.product.publish(self.owner, self.agent, version["id"]))

    def _user(self, stem):
        import uuid
        username = "%s-%s" % (stem, uuid.uuid4().hex[:8])
        return self.store.create_user(username, uuid.uuid4().hex, "user")

    def tearDown(self):
        with self.db._tx() as con:
            for owner in (self.owner, self.other):
                con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_identities")
                con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_drafts WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM platform_agents WHERE user_id=:o", o=owner)
                con.run("DELETE FROM tenant_members WHERE user_id=:o", o=owner)
                con.run("DELETE FROM platform_users WHERE id=:o", o=owner)

    def test_create_switch_and_owner_scope(self):
        dep = self.product.deploy(self.owner, self.agent,
                                  self.publications[0]["id"], "svc")
        revisions = self.product.list_service_revisions(self.owner, dep["id"])
        self.assertEqual(len(revisions), 1)
        self.assertEqual(revisions[0]["generation"], 1)
        self.assertEqual(revisions[0]["action"], "CREATE")
        self.assertEqual(revisions[0]["version_id"],
                         self.publications[0]["version_id"])
        self.assertIsNone(revisions[0]["previous_revision_id"])

        switched = self.product.switch_deployment(
            self.owner, dep["id"], self.publications[1]["id"],
            actor_id=self.owner, reason="rollout v2")
        self.assertEqual(switched["generation"], 2)
        revisions = self.product.list_service_revisions(self.owner, dep["id"])
        self.assertEqual([r["generation"] for r in revisions], [2, 1])
        self.assertEqual(revisions[0]["previous_revision_id"], revisions[1]["id"])
        self.assertEqual(revisions[0]["action"], "SWITCH")
        self.assertEqual(revisions[0]["version_id"],
                         self.publications[1]["version_id"])
        self.assertEqual(revisions[0]["reason"], "rollout v2")

        with self.assertRaises(ProductError):
            self.product.list_service_revisions(self.other, dep["id"])

    def test_switch_rejects_foreign_publication(self):
        dep = self.product.deploy(self.owner, self.agent,
                                  self.publications[0]["id"], "svc")
        other_agent = self.store.create_agent(
            self.other, "other-agent", "container", {})
        self.product.save_draft(self.other, other_agent, "configured",
                                "container", system_prompt="other")
        version = self.product.create_version(
            self.other, other_agent, "configured", "container", "other")
        publication = self.product.publish(self.other, other_agent, version["id"])
        with self.assertRaises(ProductError):
            self.product.switch_deployment(self.owner, dep["id"],
                                           publication["id"])


if __name__ == "__main__":
    unittest.main()
