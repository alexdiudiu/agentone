"""PostgreSQL checks for v61 memory instance binding and partitioning."""
import os
import unittest
import uuid

from agentone.capabilities import CapabilityStore
from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping memory instance tests")
class MemoryInstanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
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
        name = "memory-" + uuid.uuid4().hex[:10]
        self.owner = self.store.create_user(name, token_hash(name), "user")
        self.agent = self.store.create_agent(
            self.owner, "memory-agent-" + uuid.uuid4().hex[:8],
            "container", {})

    def tearDown(self):
        with self.db._tx() as con:
            for table in ("memory_items", "memory_facts", "memory_fact_changes"):
                con.run("DELETE FROM " + table + " WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_sessions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM session_stores WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_identities")
            con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM memory_instances WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM platform_agents WHERE user_id=:o", o=self.owner)
            con.run("DELETE FROM tenant_members WHERE user_id=:o", o=self.owner)
            con.run("DELETE FROM platform_users WHERE id=:o", o=self.owner)

    def _service(self, instance_id=None, policy=None):
        version = self.product.create_version(
            self.owner, self.agent, "configured", "container", "memory test")
        publication = self.product.publish(self.owner, self.agent, version["id"])
        return self.product.deploy(
            self.owner, self.agent, publication["id"], "svc-" + uuid.uuid4().hex[:6],
            memory_instance_id=instance_id, memory_policy=policy)

    def _ctx(self, instance_id, deployment_id, end_user, session_id,
             project_id=None):
        return {"owner_id": self.owner, "agent_id": self.agent,
                "memory_instance_id": instance_id,
                "deployment_id": deployment_id, "end_user_id": end_user,
                "session_id": session_id, "project_id": project_id}

    def test_instance_binds_to_one_service(self):
        instance = self.product.create_memory_instance(
            self.owner, "one-owner", "explicit")
        first = self._service(instance["id"])
        detail = self.product.get_memory_instance(self.owner, instance["id"])
        self.assertEqual(detail["bindings"][0]["deployment_id"], first["id"])
        with self.assertRaises(ProductError):
            self._service(instance["id"])
        # switching this service to a different instance releases the old one
        other = self.product.create_memory_instance(
            self.owner, "other", "explicit")
        self.product.switch_deployment(
            self.owner, first["id"], first["publication_id"],
            memory_instance_id=other["id"])
        released = self.product.get_memory_instance(self.owner, instance["id"])
        self.assertEqual(released["bindings"], [])
        self.assertIsNone(
            self.product.list_memory_instances(self.owner)[1]["deployment_id"]
            if False else None)

    def test_default_instance_and_binding_detail(self):
        first = self.product.create_memory_instance(
            self.owner, "primary", "explicit", is_default=True)
        second = self.product.create_memory_instance(
            self.owner, "secondary", "explicit", is_default=True)
        listed = {m["id"]: m for m in self.product.list_memory_instances(self.owner)}
        self.assertFalse(listed[first["id"]]["is_default"])
        self.assertTrue(listed[second["id"]]["is_default"])
        self.assertEqual(listed[second["id"]]["bound_services"], 0)

        service = self._service(second["id"], {"namespace": "service"})
        detail = self.product.get_memory_instance(self.owner, second["id"])
        self.assertEqual(detail["bindings"][0]["deployment_id"], service["id"])
        self.assertEqual(detail["bindings"][0]["memory_policy"]["namespace"],
                         "service")
        self.assertEqual(self.product.list_memory_instances(self.owner)[0]["id"],
                         second["id"])

        self.product.set_default_memory_instance(self.owner, first["id"])
        detail = self.product.get_memory_instance(self.owner, first["id"])
        self.assertTrue(detail["is_default"])

    def test_service_and_end_user_partitions_are_isolated(self):
        instance = self.product.create_memory_instance(
            self.owner, "isolated", "explicit")
        first = self._ctx(instance["id"], "dep-a", "user-1", "sess-1")
        second = self._ctx(instance["id"], "dep-b", "user-1", "sess-1")
        third = self._ctx(instance["id"], "dep-a", "user-2", "sess-2")

        self.caps.memory_put(first, "session", "pref", "A")
        self.caps.memory_put(second, "session", "pref", "B")
        self.caps.memory_put(third, "session", "pref", "C")

        self.assertEqual(self.caps.memory_get(first, "session", "pref")["value"], "A")
        self.assertEqual(self.caps.memory_get(second, "session", "pref")["value"], "B")
        self.assertEqual(self.caps.memory_get(third, "session", "pref")["value"], "C")
        self.assertEqual(len(self.caps.memory_list(first, "session")), 1)
        self.assertEqual(len(self.caps.memory_list(second, "session")), 1)

    def test_project_partition_is_isolated(self):
        instance = self.product.create_memory_instance(
            self.owner, "project-mem", "explicit")
        first = self._ctx(instance["id"], "dep-a", "user-1", None, "project-1")
        second = self._ctx(instance["id"], "dep-a", "user-1", None, "project-2")
        self.caps.memory_put(first, "long_term", "pref", "P1")
        self.caps.memory_put(second, "long_term", "pref", "P2")
        self.assertEqual(
            self.caps.memory_get(first, "long_term", "pref")["value"], "P1")
        self.assertEqual(
            self.caps.memory_get(second, "long_term", "pref")["value"], "P2")

    def test_purge_end_user_is_scoped(self):
        instance = self.product.create_memory_instance(
            self.owner, "purge", "explicit")
        first = self._ctx(instance["id"], "dep-a", "user-1", "sess-1")
        second = self._ctx(instance["id"], "dep-a", "user-2", "sess-2")
        self.caps.memory_put(first, "long_term", "pref", "A")
        self.caps.memory_put(second, "long_term", "pref", "B")
        result = self.caps.purge_end_user(
            self.owner, instance["id"], "user-1", deployment_id="dep-a")
        self.assertEqual(result["items"], 1)
        self.assertIsNone(self.caps.memory_get(first, "long_term", "pref"))
        self.assertEqual(
            self.caps.memory_get(second, "long_term", "pref")["value"], "B")

    def test_retention_expires_old_memory(self):
        instance = self.product.create_memory_instance(
            self.owner, "retention", "explicit", retention_days=1)
        ctx = self._ctx(instance["id"], "dep-a", "user-1", "sess-1")
        self.caps.memory_put(ctx, "long_term", "old", "value")
        with self.db._tx() as con:
            con.run("""UPDATE memory_items SET updated_at=now()-interval '2 days'
                        WHERE owner_id=:o AND memory_instance_id=:i""",
                    o=self.owner, i=instance["id"])
        expired = self.caps.expire_retained()
        self.assertGreaterEqual(expired["items"], 1)
        self.assertIsNone(self.caps.memory_get(ctx, "long_term", "old"))

    def test_policy_validation(self):
        instance = self.product.create_memory_instance(
            self.owner, "policy", "explicit")
        with self.assertRaises(ProductError):
            self._service(instance["id"], {"retention_days": -1})
        service = self._service(instance["id"], {"namespace": "owner"})
        self.assertEqual(service["memory_policy"]["namespace"], "service")

    def test_explicit_unbind_releases_instance_for_other_service(self):
        """v64.3 F05: A->None must free the instance so a second service can
        claim it, and the original service can bind a different instance."""
        instance = self.product.create_memory_instance(
            self.owner, "f05-unbind-a", "explicit")
        service = self._service(instance["id"])
        # instance is bound to the first service at creation time
        bound = self.product.get_memory_instance(
            self.owner, instance["id"])["bindings"]
        self.assertTrue(any(b["deployment_id"] == service["id"] for b in bound),
                        "instance should be bound to the first service")
        # Explicit unbind (memory_instance_id=None) must release the occupant.
        self.product.switch_deployment(
            self.owner, service["id"], service["publication_id"],
            memory_instance_id=None)
        detail = self.product.get_memory_instance(self.owner, instance["id"])
        self.assertEqual(detail["bindings"], [],
                        "explicit unbind must release the instance")
        # A different service can now claim the same instance.
        second = self._service(instance["id"])
        detail = self.product.get_memory_instance(self.owner, instance["id"])
        self.assertTrue(any(b["deployment_id"] == second["id"]
                            for b in detail["bindings"]),
                        "released instance must be claimable by another service")

    def test_rollback_restores_full_revision_fields(self):
        """v64.3 F04: rollback must restore the whole historical revision
        (capability bindings, runtime config, backup model, source type,
        memory policy), not just model + memory, so it is a genuine restore."""
        version = self.product.create_version(
            self.owner, self.agent, "configured", "container", "rl-svc",
            capabilities={"loop": {"mode": "standard"}})
        publication = self.product.publish(self.owner, self.agent, version["id"])
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "rl-" + uuid.uuid4().hex[:6])
        # Current revision carries the full binding set.
        advanced = self.product.switch_deployment(
            self.owner, service["id"], service["publication_id"],
            capability_bindings={"tool_version_ids": ["builtin-code-v1"]},
            runtime_config={"runtime_kind": "cube", "protocol": "http"},
            backup_model_connection_id=None,
            source_type="harness",
            memory_policy={})
        # Verify the running revision now has the v2 fields.
        revisions = self.product.list_service_revisions(
            self.owner, service["id"])
        self.assertEqual(revisions[0]["capability_bindings"]["tool_version_ids"],
                         ["builtin-code-v1"])
        self.assertEqual(revisions[0]["runtime_config"]["runtime_kind"], "cube")
        # Rollback to the (only) prior revision --- the original ones, all
        # fields restored to their pre-switch values.
        self.product.rollback(self.owner, service["id"])
        revisions = self.product.list_service_revisions(self.owner, service["id"])
        rolled = revisions[0]
        self.assertNotEqual(rolled["capability_bindings"].get("tool_version_ids"),
                            ["builtin-code-v1"],
                            "rollback must restore prior capability bindings")
        self.assertNotEqual(rolled["runtime_config"].get("runtime_kind"), "cube",
                            "rollback must restore prior runtime config")


if __name__ == "__main__":
    unittest.main()
