"""Tool Center and versioned tool bindings (PostgreSQL)."""
import os
import unittest
import uuid

from agentone.capabilities import CapabilityError, CapabilityStore
from agentone.product import ProductStore
from agentone.store import PlatformStore

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping tool center tests")
class ToolCenterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from provider import task_ledger as L
        cls.db = L.Ledger(DSN)
        L.ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        cls.store = PlatformStore(cls.db)
        cls.store.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()
        cls.caps = CapabilityStore(cls.db)
        cls.caps.init()

    def test_builtin_versions_and_custom_tool(self):
        owner = self.store.create_user("tool-" + uuid.uuid4().hex[:8],
                                       "tok-" + uuid.uuid4().hex[:8], "user")
        tools = {tool["name"]: tool for tool in self.caps.list_tools(owner)}
        self.assertIn("Code Interpreter", tools)
        self.assertIn("Browser", tools)
        code = next(tool for tool in tools.values()
                    if tool["name"] == "Code Interpreter")
        versions = self.caps.list_tool_versions(owner, code["id"])
        self.assertEqual(versions[0]["id"], "builtin-code-v1")
        self.assertEqual(versions[0]["tool_kind"], "code")

        custom = self.caps.create_tool(owner, "expense-api-" + uuid.uuid4().hex[:8],
                                       "expense lookup")
        version = self.caps.create_tool_version(
            owner, custom["id"], execution_mode="remote",
            tool_kind="custom", image=None, timeout_seconds=30)
        self.assertEqual(version["seq"], 1)
        self.assertEqual(version["tool_kind"], "custom")
        caps = self.caps.normalize(owner, {
            "tool_version_ids": ["builtin-code-v1", version["id"]],
            "tools": {"code": True, "browser": False}})
        self.assertIn("builtin-code-v1", caps["tool_version_ids"])
        self.assertIn(version["id"], caps["tool_version_ids"])
        self.assertTrue(caps["tools"]["code"])
        self.assertFalse(caps["tools"]["browser"])
        context = self.caps.runtime_context(owner, caps)
        ids = {item["id"] for item in context["tool_versions"]}
        self.assertIn("builtin-code-v1", ids)
        self.assertIn(version["id"], ids)

    def test_inactive_or_foreign_tool_version_is_rejected(self):
        owner = self.store.create_user("tool2-" + uuid.uuid4().hex[:8],
                                       "tok2-" + uuid.uuid4().hex[:8], "user")
        other = self.store.create_user("tool3-" + uuid.uuid4().hex[:8],
                                       "tok3-" + uuid.uuid4().hex[:8], "user")
        tool = self.caps.create_tool(other, "other-" + uuid.uuid4().hex[:8])
        version = self.caps.create_tool_version(
            other, tool["id"], execution_mode="managed")
        with self.assertRaises(CapabilityError):
            self.caps.normalize(owner, {"tool_version_ids": [version["id"]]})

    def test_tool_session_reuse_and_invocation(self):
        owner = self.store.create_user("ts-" + uuid.uuid4().hex[:8],
                                       "tok-" + uuid.uuid4().hex[:8], "user")
        session_a = "session-a-" + uuid.uuid4().hex[:8]
        session_b = "session-b-" + uuid.uuid4().hex[:8]
        first = self.caps.get_or_create_tool_session(
            owner, session_a, "builtin-code-v1")
        again = self.caps.get_or_create_tool_session(
            owner, session_a, "builtin-code-v1")
        other = self.caps.get_or_create_tool_session(
            owner, session_b, "builtin-code-v1")
        self.assertEqual(first["id"], again["id"])
        self.assertNotEqual(first["id"], other["id"])
        invocation = self.caps.begin_tool_invocation(
            owner, first["id"], "builtin-code-v1",
            turn_id="turn-a", job_id="job-a", args_sha256="a" * 64,
            invocation_key="tool-call:job-a:1:1")
        self.assertFalse(invocation["existing"])
        self.caps.finish_tool_invocation(
            invocation["id"], "SUCCEEDED", result={"state": "SUCCEEDED"})
        duplicate = self.caps.begin_tool_invocation(
            owner, first["id"], "builtin-code-v1",
            turn_id="turn-a", job_id="job-a", args_sha256="a" * 64,
            invocation_key="tool-call:job-a:1:1")
        self.assertTrue(duplicate["existing"])
        self.assertEqual(duplicate["id"], invocation["id"])
        self.assertEqual(duplicate["result"], {"state": "SUCCEEDED"})
        rows = self.caps.list_tool_invocations(owner, first["id"])
        self.assertEqual(rows[0]["state"], "SUCCEEDED")
        self.caps.close_tool_session(owner, first["id"])
        with self.assertRaises(CapabilityError):
            self.caps.close_tool_session(owner, first["id"])

    def test_tool_usage_summary(self):
        owner = self.store.create_user("usage-" + uuid.uuid4().hex[:8],
                                       "tok-" + uuid.uuid4().hex[:8], "user")
        session = self.caps.get_or_create_tool_session(
            owner, "usage-session-" + uuid.uuid4().hex[:8],
            "builtin-code-v1")
        first = self.caps.begin_tool_invocation(
            owner, session["id"], "builtin-code-v1",
            invocation_key="usage-1", managed_by="api",
            input_manifest=[{"path": "a.csv", "size": 10}])
        self.caps.finish_tool_invocation(
            first["id"], "SUCCEEDED",
            output_manifest=[{"path": "summary.txt", "size": 5}])
        second = self.caps.begin_tool_invocation(
            owner, session["id"], "builtin-code-v1",
            invocation_key="usage-2", managed_by="api",
            input_manifest=[{"path": "b.csv", "size": 7}])
        self.caps.finish_tool_invocation(second["id"], "FAILED",
                                         error="boom")

        stats = self.caps.tool_usage(owner, "builtin-code", days=7)
        summary = stats["summary"]
        self.assertEqual(summary["invocations"], 2)
        self.assertEqual(summary["succeeded"], 1)
        self.assertEqual(summary["failed"], 1)
        self.assertEqual(summary["success_rate"], 0.5)
        self.assertEqual(summary["input_bytes"], 17)
        self.assertEqual(summary["output_bytes"], 5)
        code_version = next(v for v in stats["versions"]
                            if v["id"] == "builtin-code-v1")
        self.assertEqual(code_version["invocations"], 2)
        self.assertEqual(code_version["input_bytes"], 17)
        self.assertEqual(len(stats["recent"]), 2)
        self.assertEqual(stats["recent"][0]["state"], "FAILED")

        stranger = self.store.create_user(
            "usage-other-" + uuid.uuid4().hex[:8],
            "tok-" + uuid.uuid4().hex[:8], "user")
        other = self.caps.tool_usage(stranger, "builtin-code", days=7)
        self.assertEqual(other["summary"]["invocations"], 0)
        self.assertEqual(other["recent"], [])
