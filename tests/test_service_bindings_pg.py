"""PostgreSQL checks for v61 service-level capability bindings."""
import os
import unittest
import uuid
from unittest.mock import patch

from agentone import config

from agentone.capabilities import CapabilityStore
from agentone.product import ProductError, ProductStore
from agentone.store import PlatformStore, token_hash
from agentone.vpc import VpcLedger
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping service binding tests")
class ServiceBindingTests(unittest.TestCase):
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
        cls.vpcs = VpcLedger(cls.db)
        cls.vpcs.init()
        cls.caps = CapabilityStore(cls.db)
        cls.caps.init()

    def setUp(self):
        name = "bind-" + uuid.uuid4().hex[:10]
        self.owner = self.store.create_user(name, token_hash(name), "user")
        self.agent = self.store.create_agent(
            self.owner, "bind-agent-" + uuid.uuid4().hex[:8],
            "container", {})

    def tearDown(self):
        with self.db._tx() as con:
            con.run("DELETE FROM skill_distributions WHERE owner_id=:o", o=self.owner)
            con.run("""DELETE FROM skill_versions WHERE skill_id IN
                         (SELECT id FROM skills WHERE owner_id=:o)""", o=self.owner)
            con.run("DELETE FROM skills WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_sessions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM session_stores WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_service_revisions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_identities")
            con.run("DELETE FROM vpcs WHERE tenant=:o", o=self.owner)
            con.run("DELETE FROM agent_deployments WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_publications WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM agent_versions WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM platform_agents WHERE user_id=:o", o=self.owner)
            con.run("DELETE FROM tenant_members WHERE user_id=:o", o=self.owner)
            con.run("DELETE FROM model_connections WHERE owner_id=:o", o=self.owner)
            con.run("DELETE FROM platform_users WHERE id=:o", o=self.owner)

    def _publication(self, capabilities=None):
        version = self.product.create_version(
            self.owner, self.agent, "configured", "container", "binding test",
            capabilities=capabilities)
        return self.product.publish(self.owner, self.agent, version["id"])

    def test_sandbox_override_is_stored_and_applied(self):
        publication = self._publication()
        version_id = self.product.publication_version_id(
            self.owner, publication["id"])
        bindings = self.product.normalize_capability_bindings(
            self.owner, version_id,
            {"tool_version_ids": ["builtin-code-v1"], "tools": {"code": True}})
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "svc",
            capability_bindings=bindings)
        self.assertEqual(bindings["tool_version_ids"], ["builtin-code-v1"])
        revisions = self.product.list_service_revisions(self.owner, service["id"])
        self.assertEqual(revisions[0]["capability_bindings"]["tool_version_ids"],
                         ["builtin-code-v1"])
        session = self.product.create_session(self.owner, service["id"], "one")
        endpoint = self.product.get_endpoint_session(
            self.owner, session["id"])
        self.assertEqual(endpoint["capability_bindings"]["tools"]["code"], True)
        version = self.product.get_version(self.owner, endpoint["version_id"])
        effective = self.product.apply_service_bindings(version, endpoint)
        self.assertEqual(effective["capabilities"]["tool_version_ids"],
                         ["builtin-code-v1"])

    @patch.object(config, "MCP_TOOL_PROJECTION", True)
    def test_mcp_override_pins_projection(self):
        publication = self._publication()
        version_id = self.product.publication_version_id(
            self.owner, publication["id"])
        bindings = self.product.normalize_capability_bindings(
            self.owner, version_id,
            {"mcp_external": [{"server_id": "builtin-mcp-platform",
                               "tools": ["runtime_info"]}]})
        self.assertEqual(bindings["mcp_external"][0]["server_id"],
                         "builtin-mcp-platform")
        self.assertTrue(bindings["mcp_external"][0]["tool_version_ids"])
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "mcp-svc",
            capability_bindings=bindings)
        revisions = self.product.list_service_revisions(self.owner, service["id"])
        self.assertEqual(
            revisions[0]["capability_bindings"]["mcp_external"][0]["tools"],
            ["runtime_info"])

    def test_deploy_snapshots_version_bindings(self):
        publication = self._publication({
            "tool_version_ids": ["builtin-code-v1"],
            "tools": {"code": True, "browser": False}})
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "snapshot-svc")
        revisions = self.product.list_service_revisions(self.owner, service["id"])
        self.assertEqual(revisions[0]["capability_bindings"]["tool_version_ids"],
                         ["builtin-code-v1"])
        self.assertTrue(revisions[0]["capability_bindings"]["tools"]["code"])

    def test_version_slot_limit_is_enforced(self):
        publication = self._publication({"slot_policy": {"mcp_max": 0}})
        version_id = self.product.publication_version_id(
            self.owner, publication["id"])
        with self.assertRaises(ProductError):
            self.product.normalize_capability_bindings(
                self.owner, version_id,
                {"mcp_external": [{"server_id": "builtin-mcp-platform",
                                   "tools": ["runtime_info"]}]})

    def test_custom_runtime_is_stored_on_revision(self):
        publication = self._publication()
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "custom-svc",
            source_type="custom",
            runtime_config={"image_ref": "registry.local/demo",
                            "image_digest": "sha256:" + "a" * 64,
                            "protocol": "http", "network_mode": "public"})
        revisions = self.product.list_service_revisions(self.owner, service["id"])
        self.assertEqual(revisions[0]["source_type"], "custom")
        self.assertEqual(revisions[0]["runtime_config"]["image_ref"],
                         "registry.local/demo")

    def test_mcp_and_a2a_protocols_are_stored(self):
        publication = self._publication()
        for protocol in ("mcp", "a2a"):
            service = self.product.deploy(
                self.owner, self.agent, publication["id"], protocol + "-svc",
                runtime_config={"protocol": protocol})
            self.assertEqual(
                self.product.deployment_runtime_config(service["id"])["protocol"],
                protocol)
        multi = self.product.deploy(
            self.owner, self.agent, publication["id"], "multi-proto",
            runtime_config={"protocols": ["http", "mcp", "a2a", "agui"],
                            "primary_protocol": "http"})
        runtime = self.product.deployment_runtime_config(multi["id"])
        self.assertEqual(runtime["protocols"], ["http", "mcp", "a2a", "agui"])
        self.assertEqual(runtime["primary_protocol"], "http")
        with self.assertRaises(ProductError):
            self.product.deploy(
                self.owner, self.agent, publication["id"], "bad-proto",
                runtime_config={"protocol": "grpc"})
        with self.assertRaises(ProductError):
            self.product.deploy(
                self.owner, self.agent, publication["id"], "empty-proto",
                runtime_config={"protocols": []})

    def test_runtime_kind_override_is_applied(self):
        publication = self._publication()
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "cube-svc",
            runtime_config={"runtime_kind": "cube", "protocol": "http"})
        session = self.product.create_session(self.owner, service["id"], "one")
        endpoint = self.product.get_endpoint_session(self.owner, session["id"])
        version = self.product.get_version(self.owner, endpoint["version_id"])
        effective = self.product.apply_service_bindings(version, endpoint)
        self.assertEqual(effective["runtime_kind"], "cube")

    def test_custom_runtime_rejects_non_container(self):
        publication = self._publication()
        with self.assertRaises(ProductError):
            self.product.deploy(
                self.owner, self.agent, publication["id"], "bad-custom",
                source_type="custom",
                runtime_config={"image_ref": "registry.local/demo",
                                "runtime_kind": "cube"})

    def _model(self, name):
        import uuid
        mid = str(uuid.uuid4())
        with self.db._tx() as con:
            con.run("""INSERT INTO model_connections(id,owner_id,name,base_url,model,secret_ref,provider)
                       VALUES(:i,:o,:n,'https://model.local','demo','env:DEMO','openai')""",
                    i=mid, o=self.owner, n=name)
        return mid

    def test_primary_and_backup_model_are_stored(self):
        primary = self._model("primary")
        backup = self._model("backup")
        publication = self._publication()
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "model-svc",
            model_connection_id=primary, backup_model_connection_id=backup)
        revisions = self.product.list_service_revisions(self.owner, service["id"])
        self.assertEqual(revisions[0]["model_connection_id"], primary)
        self.assertEqual(revisions[0]["backup_model_connection_id"], backup)
        with self.assertRaises(ProductError):
            self.product.deploy(
                self.owner, self.agent, publication["id"], "same-model",
                model_connection_id=primary, backup_model_connection_id=primary)

    def test_skill_binding_creates_and_revokes_distribution(self):
        skill = self.caps.create_skill(
            self.owner, "dist-skill", "Use this skill for distribution test.")
        publication = self._publication()
        bindings = self.product.normalize_capability_bindings(
            self.owner,
            self.product.publication_version_id(self.owner, publication["id"]),
            {"skill_version_ids": [skill["version_id"]]})
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "skill-svc",
            capability_bindings=bindings)
        self.assertTrue(self.product.skill_distribution_active(
            self.owner, service["id"], skill["version_id"]))
        self.product.switch_deployment(
            self.owner, service["id"], publication["id"],
            capability_bindings={})
        self.assertFalse(self.product.skill_distribution_active(
            self.owner, service["id"], skill["version_id"]))

    def test_runtime_resources_are_validated(self):
        publication = self._publication()
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "res-svc",
            runtime_config={"resources": {"cpu": "500m", "memory": "1Gi"},
                            "lifecycle": {"max_seconds": 600}})
        runtime = self.product.deployment_runtime_config(service["id"])
        self.assertEqual(runtime["resources"]["cpu"], "500m")
        self.assertEqual(runtime["lifecycle"]["max_seconds"], 600)
        with self.assertRaises(ProductError):
            self.product.deploy(
                self.owner, self.agent, publication["id"], "bad-res",
                runtime_config={"resources": {"cpu": "fast"}})

    def test_vpc_network_binding(self):
        vpc = self.vpcs.allocate(self.owner, "svc-net")
        publication = self._publication()
        service = self.product.deploy(
            self.owner, self.agent, publication["id"], "vpc-svc",
            runtime_config={"network_mode": "vpc",
                            "network_config": {"vpc_id": vpc["id"]}})
        runtime = self.product.deployment_runtime_config(service["id"])
        self.assertEqual(runtime["network_mode"], "vpc")
        self.assertEqual(runtime["network_config"]["vpc_id"], vpc["id"])
        both = self.product.deploy(
            self.owner, self.agent, publication["id"], "both-svc",
            runtime_config={"network_mode": "both",
                            "network_config": {"vpc_id": vpc["id"]}})
        self.assertEqual(
            self.product.deployment_runtime_config(both["id"])["network_mode"],
            "both")
        with self.assertRaises(ProductError):
            self.product.deploy(
                self.owner, self.agent, publication["id"], "bad-vpc",
                runtime_config={"network_mode": "vpc",
                                "network_config": {"vpc_id": "missing"}})

    def test_unknown_override_is_rejected(self):
        publication = self._publication()
        version_id = self.product.publication_version_id(
            self.owner, publication["id"])
        with self.assertRaises(ProductError):
            self.product.normalize_capability_bindings(
                self.owner, version_id, {"memory_instance_id": "not-allowed"})


if __name__ == "__main__":
    unittest.main()
