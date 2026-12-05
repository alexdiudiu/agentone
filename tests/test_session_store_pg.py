"""PostgreSQL checks for v60.5a service modes and session stores."""
import os
import unittest
import uuid

from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping session store tests")
class SessionStoreTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.store = PlatformStore(self.db)
        self.store.init()
        self.product = ProductStore(self.db)
        self.product.init()
        self.owner = self._user("store")
        self.agent = self.store.create_agent(
            self.owner, "store-agent-" + uuid.uuid4().hex[:8],
            "container", {})

    def tearDown(self):
        with self.db._tx() as con:
            con.run("""DELETE FROM agent_sessions WHERE owner_id=:o""", o=self.owner)
            con.run("""DELETE FROM projects WHERE owner_id=:o""", o=self.owner)
            con.run("""DELETE FROM session_stores WHERE owner_id=:o""", o=self.owner)
            con.run("""DELETE FROM agent_service_revisions WHERE owner_id=:o""", o=self.owner)
            con.run("""DELETE FROM agent_deployments WHERE owner_id=:o""", o=self.owner)
            con.run("""DELETE FROM agent_publications WHERE owner_id=:o""", o=self.owner)
            con.run("""DELETE FROM agent_versions WHERE owner_id=:o""", o=self.owner)
            con.run("""DELETE FROM platform_agents WHERE user_id=:o""", o=self.owner)
            con.run("""DELETE FROM tenant_members WHERE user_id=:o""", o=self.owner)
            con.run("""DELETE FROM platform_users WHERE id=:o""", o=self.owner)

    def _user(self, prefix):
        name = "%s-%s" % (prefix, uuid.uuid4().hex[:10])
        return self.store.create_user(name, token_hash(name), "user")

    def _service(self):
        version = self.product.create_version(
            self.owner, self.agent, "configured", "container", "store test")
        publication = self.product.publish(
            self.owner, self.agent, version["id"])
        return self.product.deploy(
            self.owner, self.agent, publication["id"], "svc")

    def test_service_owns_dedicated_store(self):
        first = self._service()
        second = self._service()
        self.assertEqual(first["service_mode"], "service")
        self.assertEqual(first["memory_scope"], "session")
        self.assertNotEqual(first["session_store_id"],
                            second["session_store_id"])
        stores = {s["id"]: s for s in
                  self.product.list_session_stores(self.owner)}
        self.assertIn(first["session_store_id"], stores)
        store = self.product.get_session_store(
            self.owner, first["session_store_id"])
        self.assertEqual(store["deployment_id"], first["id"])
        self.assertEqual(store["service_mode"], "service")
        self.assertEqual(store["total_sessions"], 0)

        session = self.product.create_session(
            self.owner, first["id"], "one")
        self.assertEqual(session["session_store_id"],
                         first["session_store_id"])
        store = self.product.get_session_store(
            self.owner, first["session_store_id"])
        self.assertEqual(store["total_sessions"], 1)
        self.assertEqual(store["active_sessions"], 1)
        self.assertEqual(store["end_users"], 0)

        first_sessions = self.product.list_sessions(
            self.owner, session_store_id=first["session_store_id"])
        second_sessions = self.product.list_sessions(
            self.owner, session_store_id=second["session_store_id"])
        self.assertEqual([s["id"] for s in first_sessions], [session["id"]])
        self.assertEqual(second_sessions, [])

        deployments = {d["id"]: d for d in
                       self.product.list_deployments(self.owner)}
        self.assertEqual(
            deployments[first["id"]]["session_store_id"],
            first["session_store_id"])
        self.assertEqual(
            deployments[first["id"]]["service_mode"], "service")

    def test_mode_is_fixed_and_projects_need_session_mode(self):
        service = self._service()
        with self.assertRaises(ProductError):
            self.product.deploy(
                self.owner, self.agent, service["publication_id"],
                "later", service_mode="session")
        with self.assertRaises(ProductError):
            self.product.create_project(
                self.owner, service["id"], "project")
        # Unknown modes are rejected before any deployment is written.
        with self.assertRaises(ProductError):
            self.product.deploy(
                self.owner, self.agent, service["publication_id"],
                "bad", service_mode="unknown")


if __name__ == "__main__":
    unittest.main()
