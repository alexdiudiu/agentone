"""PostgreSQL checks for the builtin MCP registration migration."""
import os
import unittest
import uuid
from unittest.mock import patch

from agentone import config

from agentone.capabilities import CapabilityError, CapabilityStore
from agentone.store import PlatformStore, token_hash
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping builtin MCP tests")
class BuiltinMCPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = Ledger(DSN)
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.caps = CapabilityStore(cls.db)
        cls.caps.init()

    def setUp(self):
        self.owner = self.store.create_user(
            "mcp-builtin-" + uuid.uuid4().hex[:8],
            token_hash(uuid.uuid4().hex), "user")

    def tearDown(self):
        with self.db._tx() as con:
            con.run("DELETE FROM external_mcp_calls WHERE owner_id=:o",
                    o=self.owner)
            con.run("DELETE FROM tenant_members WHERE user_id=:o",
                    o=self.owner)
            con.run("DELETE FROM platform_users WHERE id=:o", o=self.owner)

    def test_builtin_server_is_registered_and_bindable(self):
        servers = {s["name"]: s for s in self.caps.list_mcp_servers(self.owner)}
        self.assertIn("平台内置 MCP", servers)
        builtin = servers["平台内置 MCP"]
        self.assertEqual(builtin["scope"], "builtin")
        self.assertEqual({t["name"] for t in builtin["tools"]},
                         {"runtime_info", "workspace_rules"})
        normalized = self.caps.normalize(self.owner, {
            "mcp_external": [{
                "server_id": builtin["id"],
                "tools": ["runtime_info"]}]})
        self.assertEqual(normalized["mcp_external"][0]["tools"],
                         ["runtime_info"])
        with self.assertRaises(CapabilityError):
            self.caps.set_mcp_server_state(
                self.owner, builtin["id"], "offline")
        refreshed = self.caps.refresh_mcp_server(
            self.owner, builtin["id"])
        self.assertEqual(refreshed["scope"], "builtin")

    @patch.object(config, "MCP_TOOL_PROJECTION", True)
    def test_builtin_projection_is_isolated_per_owner(self):
        builtin = {s["name"]: s for s in
                   self.caps.list_mcp_servers(self.owner)}["平台内置 MCP"]
        first = self.caps.normalize(self.owner, {
            "mcp_external": [{"server_id": builtin["id"],
                              "tools": ["runtime_info"]}]})
        other = self.store.create_user(
            "mcp-builtin-" + uuid.uuid4().hex[:8],
            token_hash(uuid.uuid4().hex), "user")
        second = self.caps.normalize(other, {
            "mcp_external": [{"server_id": builtin["id"],
                              "tools": ["runtime_info"]}]})
        first_ids = first["mcp_external"][0]["tool_version_ids"]
        second_ids = second["mcp_external"][0]["tool_version_ids"]
        self.assertTrue(first_ids and second_ids)
        with self.db._tx() as con:
            owners = {r[0] for r in con.run(
                """SELECT t.owner_id FROM tool_versions v
                     JOIN tools t ON t.id=v.tool_id
                    WHERE v.id=ANY(CAST(:ids AS text[]))""",
                ids=first_ids + second_ids)}
        self.assertEqual(owners, {self.owner, other})

    def test_builtin_call_routes_to_internal_client(self):
        result = self.caps.mcp_external_call(
            self.owner, "builtin-mcp-platform", "runtime_info",
            {"kind": "container"})
        self.assertEqual(result["tool"], "runtime_info")
        self.assertEqual(result["result"].get("kind"), "container")
        self.assertTrue(result["call_id"])


if __name__ == "__main__":
    unittest.main()
