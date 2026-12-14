"""v65 phase 2: end-to-end two-tenant isolation over product resources.

Runs on an independent *_test database and uses the product layer directly
(no HTTP traffic, no preview resources).  Two tenants each walk the
"agent -> version -> publish -> deploy -> session -> turn -> file" path, then
we assert cross-tenant reads/writes are refused by RLS and that each tenant
never sees the other's entities.

This complements the unit-level RLS checks in test_v65_multitenant_pg.py by
proving the real product resource tables are tenant-scoped end to end.
"""
import os
import unittest
import uuid


from provider.task_ledger import Ledger, ensure_test_database, tenant_context
from agentone.store import PlatformStore, token_hash
from agentone.product import ProductStore, ProductError

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping v65 e2e tests")
class V65EndToEndIsolationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agentone.capabilities import CapabilityStore
        cls.db = Ledger(DSN)
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()
        cls.caps = CapabilityStore(cls.db)
        cls.caps.init()

    def setUp(self):
        self.x = uuid.uuid4().hex[:6]
        self.u_a = self.store.create_user("a-" + self.x, token_hash("a-" + self.x), "user")
        self.u_b = self.store.create_user("b-" + self.x, token_hash("b-" + self.x), "user")
        self.t_a = self.store.create_tenant("et-a-" + self.x, self.u_a)
        self.t_b = self.store.create_tenant("et-b-" + self.x, self.u_b)
        self.store.add_tenant_member(self.t_a["id"], self.u_a, "admin")
        self.store.add_tenant_member(self.t_b["id"], self.u_b, "admin")

    def test_two_tenants_can_write_and_cannot_access_each_others_resources(self):
        resources = []
        for tenant, owner in ((self.t_a, self.u_a), (self.t_b, self.u_b)):
            with tenant_context(tenant["id"]):
                agent = self.store.create_agent(owner, "agent", "container", {})
                version = self.product.create_version(
                    owner, agent, "configured", "container", "test")
                publication = self.product.publish(owner, agent, version["id"])
                deployment = self.product.deploy(owner, agent, publication["id"], "service")
                session = self.product.create_session(owner, deployment["id"], "session")
                turn = self.product.create_turn(owner, session["id"], "hello")
                self.product.commit_file(owner, session["id"], "hello.txt", b"hello")
                skill = self.caps.create_skill(owner, "skill", "test content")
                self.assertIn(skill["id"], {row["id"] for row in self.caps.list_skills(owner)})
                self.assertIsNotNone(self.product.get_turn(turn["id"]))
                self.assertEqual(self.product.file(owner, session["id"], "hello.txt")["bytes"], 5)
                resources.append((owner, deployment["id"], session["id"], turn["id"]))

        for tenant, (owner, deployment, session, turn) in zip(
                (self.t_b, self.t_a), resources):
            with tenant_context(tenant["id"]):
                self.assertIsNone(self.product.get_deployment(owner, deployment))
                self.assertIsNone(self.product.get_session(owner, session))
                self.assertIsNone(self.product.get_turn(turn))
                self.assertIsNone(self.product.file(owner, session, "hello.txt"))
                with self.assertRaises(ProductError):
                    self.product.commit_file(owner, session, "hello.txt", b"foreign")
                with self.db._tx() as con:
                    self.assertEqual(con.run(
                        "UPDATE session_files SET bytes=0 WHERE session_id=:s RETURNING name",
                        s=session), [])
