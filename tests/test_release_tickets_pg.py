"""PostgreSQL checks for v59 release tickets and rollback.

Requires LEDGER_DSN pointing at a dedicated ``*_test`` database.
"""
import os
import unittest
import uuid

from unittest import mock

from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping release ticket tests")
class ReleaseTicketTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.store = PlatformStore(self.db)
        self.store.init()
        self.product = ProductStore(self.db)
        self.product.init()
        self.owner = self._user("release")
        self.other = self._user("release-other")
        self.agent = self.store.create_agent(
            self.owner, "release-agent-" + uuid.uuid4().hex[:8],
            "container", {})

    def tearDown(self):
        with self.db._tx() as con:
            for owner in (self.owner, self.other):
                con.run("DELETE FROM release_tickets WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=owner)
                con.run("DELETE FROM platform_agents WHERE user_id=:o", o=owner)
                con.run("DELETE FROM tenant_members WHERE user_id=:o", o=owner)
                con.run("DELETE FROM platform_users WHERE id=:o", o=owner)

    def _user(self, prefix):
        name = "%s-%s" % (prefix, uuid.uuid4().hex[:10])
        return self.store.create_user(name, token_hash(name), "user")

    def _version(self, prompt):
        return self.product.create_version(
            self.owner, self.agent, "configured", "container", prompt)

    def _service(self):
        first = self._version("v1")
        publication = self.product.publish(self.owner, self.agent, first["id"])
        deployment = self.product.deploy(
            self.owner, self.agent, publication["id"], "svc")
        return first, publication, deployment

    def test_release_then_rollback(self):
        first, _pub1, deployment = self._service()
        second = self._version("v2")
        pub2 = self.product.publish(self.owner, self.agent, second["id"])

        result = self.product.release(
            self.owner, deployment["id"], pub2["id"],
            actor_id=self.owner, reason="release v2")
        self.assertEqual(result["action"], "RELEASE")
        self.assertEqual(result["state"], "SUCCEEDED")
        self.assertEqual(result["generation"], 2)
        self.assertTrue(result.get("release_id"))
        ticket = self.product.get_release(
            self.owner, result["release_id"])
        self.assertEqual(ticket["target_version_id"], second["id"])
        self.assertEqual(ticket["target_version_seq"], second["seq"])
        self.assertEqual(ticket["revision_generation"], 2)
        self.assertEqual(ticket["state"], "SUCCEEDED")
        self.assertEqual(ticket["reason"], "release v2")

        rolled = self.product.rollback(
            self.owner, deployment["id"], actor_id=self.owner)
        self.assertEqual(rolled["action"], "ROLLBACK")
        self.assertEqual(rolled["version_id"], first["id"])
        self.assertEqual(rolled["generation"], 3)
        current = self.product.get_deployment(self.owner, deployment["id"])
        self.assertEqual(current["active_version_id"], first["id"])
        self.assertEqual(current["generation"], 3)

        tickets = self.product.list_releases(
            self.owner, deployment["id"])
        self.assertEqual(len(tickets), 2)
        self.assertEqual(tickets[0]["action"], "ROLLBACK")
        self.assertEqual(tickets[0]["revision_generation"], 3)
        self.assertEqual(tickets[1]["action"], "RELEASE")
        revisions = self.product.list_service_revisions(
            self.owner, deployment["id"])
        self.assertEqual(revisions[0]["action"], "ROLLBACK")
        self.assertEqual(revisions[0]["version_id"], first["id"])

    def test_failed_release_keeps_ticket_and_deployment(self):
        _first, _pub1, deployment = self._service()
        second = self._version("v2")
        pub2 = self.product.publish(self.owner, self.agent, second["id"])
        with mock.patch.object(
                self.product, "switch_deployment",
                side_effect=ProductError("switch failed")):
            with self.assertRaises(ProductError):
                self.product.release(
                    self.owner, deployment["id"], pub2["id"],
                    actor_id=self.owner, reason="will fail")
        tickets = self.product.list_releases(
            self.owner, deployment["id"])
        self.assertEqual(len(tickets), 1)
        self.assertEqual(tickets[0]["state"], "FAILED")
        self.assertIn("switch failed", tickets[0]["error"])
        current = self.product.get_deployment(self.owner, deployment["id"])
        self.assertEqual(current["generation"], 1)

    def test_rollback_requires_previous_revision(self):
        _first, _pub1, deployment = self._service()
        with self.assertRaises(ProductError):
            self.product.rollback(
                self.owner, deployment["id"], actor_id=self.owner)

    def test_release_is_owner_scoped(self):
        _first, pub1, deployment = self._service()
        with self.assertRaises(ProductError):
            self.product.release(self.other, deployment["id"], pub1["id"])
        with self.assertRaises(ProductError):
            self.product.list_releases(self.other, deployment["id"])
        with self.assertRaises(ProductError):
            self.product.get_release(self.other, "missing")


if __name__ == "__main__":
    unittest.main()
