"""Loop approval transitions against a dedicated PostgreSQL test database."""
import os
import unittest
import uuid

from agentone import loop_policy
from agentone.policy import PolicyStore
from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore
from provider.task_ledger import Ledger, ensure_test_database, tenant_context


@unittest.skipUnless(os.environ.get("LEDGER_DSN"), "isolated PostgreSQL DSN required")
class LoopPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Ledger(os.environ["LEDGER_DSN"])
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()
        cls.policies = PolicyStore(cls.db)
        cls.policies.init()

    def setUp(self):
        name = "loop-" + uuid.uuid4().hex
        self.owner = self.store.create_user(name, name)
        self.tenant = self.store.create_tenant(name, self.owner)["id"]
        self.enterContext(tenant_context(self.tenant))
        agent = self.store.create_agent(self.owner, name, "container", {})
        v = self.product.create_version(self.owner, agent, "configured", "container", "Return OK")
        publication = self.product.publish(self.owner, agent, v["id"])
        dep = self.product.deploy(self.owner, agent, publication["id"], name)
        self.session = self.product.create_session(self.owner, dep["id"], name)["id"]
        self.turn = self.product.create_turn(self.owner, self.session, name)["id"]
        self.payload = {"turn_id": self.turn, "kind": "agent_turn", "runtime_kind": "container"}
        self.job = self.db.enqueue("agent_turn", self.payload, tenant=self.owner)
        self.product.attach_turn_job(self.turn, self.job)

    def policy(self, effect):
        self.policies.create_version(
            self.tenant, [{"effect": effect, "actions": ["loop.execute"]}],
            "loop test", "test", layer="loop")

    def gate(self):
        claim = self.db.claim("worker", job_id=self.job)
        self.assertIsNotNone(claim)
        return loop_policy.gate_claim(self.product, claim, self.payload, "worker")

    def approval(self):
        return self.product.get_turn(self.turn)["loop_approval_id"]

    def test_wait_version_change_and_resume_once(self):
        self.policy("require_approval")
        self.assertFalse(self.gate())
        first = self.approval()
        self.assertIsNone(self.db.get(self.job)["owner"])
        self.assertIsNone(self.db.claim("other", job_id=self.job))
        self.policy("require_approval")
        self.product.decide_tool_approval(self.owner, first, "approve", "test")
        self.assertFalse(self.gate())
        current = self.approval()
        self.assertNotEqual(first, current)
        self.product.decide_tool_approval(self.owner, current, "approve", "test")
        with self.assertRaises(ProductError):
            self.product.decide_tool_approval(self.owner, current, "approve", "test")
        self.assertTrue(self.gate())
        self.assertIsNone(self.db.claim("other", job_id=self.job))
        self.assertEqual(self.db.get(self.job)["state"], "RUNNING")

    def test_deny_closes_without_effect(self):
        self.policy("deny")
        self.assertFalse(self.gate())
        self.assertEqual(self.product.get_turn(self.turn)["state"], "FAILED")
        self.assertIsNone(self.db.effect_state(self.job, "run"))
        self.assertIsNone(self.db.claim("other", job_id=self.job))

    def test_cancellation_and_late_approval(self):
        self.policy("require_approval")
        self.assertFalse(self.gate())
        self.assertTrue(self.product.cancel_endpoint_turn(self.owner, self.session, self.turn))
        with self.assertRaises(ProductError):
            self.product.decide_tool_approval(self.owner, self.approval(), "approve", "test")
        self.assertEqual(self.product.get_turn(self.turn)["state"], "CANCELLED")
        self.assertIsNone(self.db.claim("other", job_id=self.job))

    def test_expiry_and_late_approval(self):
        self.policy("require_approval")
        self.assertFalse(self.gate())
        self.assertIn(self.tenant, self.db.maintenance_tenants())
        approval = self.approval()
        with self.db._tx() as con:
            con.run("UPDATE tool_approvals SET expires_at=now()-interval '1 sec' WHERE id=:i",
                    i=approval)
        loop_policy.expire_waiting(self.product)
        with self.assertRaises(ProductError):
            self.product.decide_tool_approval(self.owner, approval, "approve", "test")
        self.assertEqual(self.product.get_turn(self.turn)["error"], "Loop approval expired")
        self.assertIsNone(self.db.claim("other", job_id=self.job))
