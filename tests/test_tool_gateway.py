"""Unit checks for the v58 internal Tool Gateway policy and audit shape."""
import unittest
from unittest import mock

from agentone import config, tool_gateway


class ToolPolicyTests(unittest.TestCase):
    def test_code_defaults(self):
        policy = tool_gateway.resolve_policy({}, "code")
        self.assertEqual(policy["timeout_seconds"],
                         config.CODE_TOOL_TIMEOUT_SECONDS)
        self.assertEqual(policy["memory_limit"], "512Mi")
        self.assertEqual(policy["memory_request"], "64Mi")
        self.assertIsNone(policy["allow_hosts"])
        self.assertFalse(policy["approval_required"])

    def test_browser_defaults(self):
        policy = tool_gateway.resolve_policy({}, "browser")
        self.assertEqual(policy["timeout_seconds"],
                         config.BROWSER_TOOL_TIMEOUT_SECONDS)
        self.assertEqual(policy["memory_limit"], "1Gi")
        self.assertEqual(policy["memory_request"], "256Mi")

    def test_timeouts_and_ttl_are_clamped(self):
        code = tool_gateway.resolve_policy(
            {"timeout_seconds": 99999, "idle_ttl_seconds": 999999}, "code")
        self.assertEqual(code["timeout_seconds"], 3600)
        self.assertEqual(code["idle_ttl_seconds"], 86400)
        browser = tool_gateway.resolve_policy(
            {"timeout_seconds": 3600}, "browser")
        self.assertEqual(browser["timeout_seconds"], 120)
        low = tool_gateway.resolve_policy(
            {"timeout_seconds": 1, "idle_ttl_seconds": -5}, "code")
        self.assertEqual(low["timeout_seconds"], 3)
        self.assertEqual(low["idle_ttl_seconds"], 0)

    def test_resource_profile_is_validated(self):
        policy = tool_gateway.resolve_policy({
            "resource_profile": {
                "memory_limit": "2Gi", "memory_request": "128Mi",
                "cpu_limit": "2", "cpu_request": "250m"}}, "code")
        self.assertEqual(policy["memory_limit"], "2Gi")
        self.assertEqual(policy["memory_request"], "128Mi")
        self.assertEqual(policy["cpu_limit"], "2")
        self.assertEqual(policy["cpu_request"], "250m")
        invalid = tool_gateway.resolve_policy({
            "resource_profile": {"memory_limit": "a lot",
                                 "cpu_limit": "lots"}}, "code")
        self.assertEqual(invalid["memory_limit"], "512Mi")
        self.assertEqual(invalid["cpu_limit"], "1")

    def test_allowlist_only_narrows_platform(self):
        with mock.patch.object(config, "BROWSER_ALLOW", ["example.com"]):
            policy = tool_gateway.resolve_policy({
                "network_policy": {
                    "allow_hosts": ["a.example.com", "evil.com"]}}, "browser")
            self.assertEqual(policy["allow_hosts"], ["a.example.com"])
        with mock.patch.object(config, "BROWSER_ALLOW", []):
            policy = tool_gateway.resolve_policy({
                "network_policy": {"allow_hosts": ["a.example.com"]}},
                "browser")
            self.assertEqual(policy["allow_hosts"], ["a.example.com"])

    def test_empty_allowlist_is_explicit_deny(self):
        with mock.patch.object(config, "BROWSER_ALLOW", ["example.com"]):
            policy = tool_gateway.resolve_policy({
                "network_policy": {"allow_hosts": []}}, "browser")
        self.assertEqual(policy["allow_hosts"], [])

    def test_approval_is_or_of_agent_and_tool(self):
        self.assertTrue(tool_gateway.approval_required(
            {"approval": {"tools": {"code": True}}}, "code"))
        self.assertTrue(tool_gateway.approval_required(
            {}, "code", {"approval_required": True}))
        self.assertFalse(tool_gateway.approval_required(
            {}, "code", {"approval_required": False}))

    def test_http_timeout_leaves_room_and_honours_floor(self):
        policy = {"timeout_seconds": 45}
        self.assertEqual(tool_gateway.http_timeout(policy), 75)
        self.assertEqual(tool_gateway.http_timeout(policy, floor=120), 120)


class FakeProduct:
    def __init__(self):
        self.calls = []

    def audit(self, owner, actor, action, resource=None, detail=None,
              application_id=None, end_user_id=None):
        self.calls.append({
            "owner": owner, "actor": actor, "action": action,
            "resource": resource, "detail": detail,
            "application_id": application_id, "end_user_id": end_user_id})


class AuditTests(unittest.TestCase):
    def test_unified_event_shape(self):
        product = FakeProduct()
        tool_gateway.audit(
            product, "owner-1", tool_kind="code",
            mode=tool_gateway.MODE_MANAGED, state="SUCCEEDED",
            tool_version_id="builtin-code-v1", invocation_id="inv-1",
            duration_ms=12, input_bytes=10, outputs=2,
            application_id="app-1", end_user_id="eu-1")
        self.assertEqual(len(product.calls), 1)
        call = product.calls[0]
        self.assertEqual(call["action"], "tool.invoke")
        self.assertEqual(call["resource"], "invocation:inv-1")
        self.assertEqual(call["detail"]["tool_kind"], "code")
        self.assertEqual(call["detail"]["mode"], "managed")
        self.assertEqual(call["detail"]["duration_ms"], 12)
        self.assertEqual(call["detail"]["input_bytes"], 10)
        self.assertEqual(call["detail"]["outputs"], 2)
        self.assertEqual(call["application_id"], "app-1")

    def test_failure_carries_code(self):
        product = FakeProduct()
        tool_gateway.audit(
            product, "owner-1", tool_kind="mcp",
            mode=tool_gateway.MODE_REMOTE, state="FAILED",
            error="upstream down", code="MCP_CALL_FAILED")
        detail = product.calls[0]["detail"]
        self.assertEqual(detail["code"], "MCP_CALL_FAILED")
        self.assertEqual(detail["error"], "upstream down")
        self.assertEqual(product.calls[0]["resource"], "tool:mcp")


if __name__ == "__main__":
    unittest.main()
