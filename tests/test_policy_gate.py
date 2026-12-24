"""v67 tool gate: deny and rejected approval must stop before side effects."""
import os
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone.api import Handler


class FakePolicies:
    def __init__(self, decision, reason="rule"):
        self.decision = decision
        self.reason = reason
        self.recorded = []

    def evaluate(self, tenant_id, **kwargs):
        return {"decision": self.decision, "reason": self.reason,
                "rule_id": "rule-1", "policy_version": 1,
                "source": "policy", "platform_policy_version": None, "layer": "tool"}

    def revisions(self, tenant_id, layer):
        return None, 1

    def record_decision(self, **kwargs):
        self.recorded.append(kwargs)
        return kwargs["decision_id"]


class FakeProduct:
    def __init__(self, approval_state="APPROVED"):
        self.approval_state = approval_state
        self.approvals = []
        self.audits = []

    def create_tool_approval(self, *args, **kwargs):
        self.approvals.append((args, kwargs))
        return {"id": "approval-1", "state": "PENDING"}

    def await_tool_approval(self, owner, approval_id, timeout=None):
        return self.approval_state

    def notify_approval(self, *args, **kwargs):
        return True

    def audit(self, *args, **kwargs):
        self.audits.append((args, kwargs))


def handler(decision, approval_state="APPROVED"):
    h = object.__new__(Handler)
    h.policies = FakePolicies(decision)
    h.product = FakeProduct(approval_state)
    h.failed_turns = []
    h._fail_turn_after_approval = lambda turn, job, why: h.failed_turns.append(why)
    return h


def gate(h):
    return h._tool_policy_gate(
        tenant_id="tenant-a", owner_id="owner-1", job_id="job-1",
        turn={"id": "turn-1", "owner_id": "owner-1"}, kind="code",
        params={"code_sha256": "abc"}, caps={})


class ToolPolicyGateTests(unittest.TestCase):
    def test_deny_stops_without_approval_or_side_effect(self):
        h = handler("DENY")
        allowed, error = gate(h)
        self.assertFalse(allowed)
        self.assertIn("denied by policy", error)
        self.assertEqual(h.product.approvals, [])
        self.assertEqual(h.failed_turns, ["DENIED"])

    def test_allow_proceeds(self):
        h = handler("ALLOW")
        allowed, error = gate(h)
        self.assertTrue(allowed)
        self.assertEqual(error, "")
        self.assertEqual(h.product.approvals, [])

    def test_approved_requirement_proceeds(self):
        h = handler("REQUIRE_APPROVAL", "APPROVED")
        allowed, error = gate(h)
        self.assertTrue(allowed)
        self.assertEqual(len(h.product.approvals), 1)
        self.assertEqual(h.failed_turns, [])

    def test_approval_started_against_superseded_policy_cannot_execute(self):
        h = handler("REQUIRE_APPROVAL", "APPROVED")
        h.policies.revisions = Mock(return_value=(2, 1))
        allowed, error = gate(h)
        self.assertFalse(allowed)
        self.assertIn("policy changed", error)
        self.assertEqual(h.failed_turns, [])

    def test_rejected_requirement_stops(self):
        h = handler("REQUIRE_APPROVAL", "REJECTED")
        allowed, error = gate(h)
        self.assertFalse(allowed)
        self.assertIn("rejected", error)
        self.assertEqual(h.failed_turns, ["REJECTED"])

    def test_expired_requirement_stops(self):
        h = handler("REQUIRE_APPROVAL", "EXPIRED")
        allowed, error = gate(h)
        self.assertFalse(allowed)
        self.assertEqual(h.failed_turns, ["EXPIRED"])

    def test_direct_entry_deny_and_approval(self):
        user = {"id": "user-1", "tenant_id": "tenant-a"}
        h = handler("DENY")
        allowed, error = h._tool_policy_gate_user(
            user=user, kind="code", params={"code_sha256": "abc"})
        self.assertFalse(allowed)
        self.assertIn("denied", error)
        self.assertEqual(h.product.approvals, [])

        h = handler("ALLOW")
        allowed, error = h._tool_policy_gate_user(
            user=user, kind="code", params={"code_sha256": "abc"})
        self.assertTrue(allowed)

        h = handler("REQUIRE_APPROVAL", "REJECTED")
        allowed, error = h._tool_policy_gate_user(
            user=user, kind="code", params={"code_sha256": "abc"})
        self.assertFalse(allowed)
        self.assertEqual(len(h.product.approvals), 1)


class AppPolicyGateTests(unittest.TestCase):
    DEP = {"tenant_id": "tenant-a", "application_id": "app-1",
           "owner_id": "owner-1", "id": "deployment-1",
           "end_user_id": "user@example.com", "credential_id": "cred-1"}

    def app_handler(self, decision):
        h = object.__new__(Handler)
        h.policies = FakePolicies(decision)
        h.product = FakeProduct()
        h.command = "POST"
        h.path = "/v1/endpoints/deployment-1/sessions"
        return h

    def test_deny_blocks_before_session_creation(self):
        h = self.app_handler("DENY")
        ok, error, code = h._app_policy_gate(self.DEP, "http", "endpoint.session.create")
        self.assertFalse(ok)
        self.assertEqual(code, "APP_POLICY_DENIED")
        self.assertIn("denied by policy", error)
        self.assertTrue(h.product.audits)

    def test_rpc_result_reads_use_the_read_policy(self):
        requests = [
            ("mcp", {"method": "tools/call", "params": {
                "name": "agent_chat_result", "arguments": {"turn_id": "turn-1"}}}),
            ("a2a", {"method": "tasks/get", "params": {"id": "turn-1"}}),
        ]
        for protocol, request in requests:
            for decision in ("DENY", "ALLOW"):
                with self.subTest(protocol=protocol, decision=decision):
                    h = self.app_handler(decision)
                    h.path = "/v1/endpoints/deployment-1/" + protocol
                    h._endpoint_protocols = Mock(return_value={protocol})
                    h._body = Mock(return_value={"id": 1, **request})
                    h._send = Mock()
                    h._endpoint_task = Mock(return_value=None)
                    dispatch = getattr(h, "_endpoint_" + protocol)
                    dispatch(self.DEP)
                    [record] = h.policies.recorded
                    self.assertEqual(record["action"], "endpoint.result.read")
                    if decision == "DENY":
                        h._endpoint_task.assert_not_called()
                        self.assertEqual(h._send.call_args.args[0], 403)
                    else:
                        h._endpoint_task.assert_called_once_with(self.DEP, "turn-1")

    def test_allow_proceeds(self):
        h = self.app_handler("ALLOW")
        ok, error, code = h._app_policy_gate(self.DEP, "http", "endpoint.session.create")
        self.assertTrue(ok)
        self.assertIsNone(code)

    def test_unsupported_approval_is_safe_deny(self):
        h = self.app_handler("REQUIRE_APPROVAL")
        ok, error, code = h._app_policy_gate(self.DEP, "http", "endpoint.call")
        self.assertFalse(ok)
        self.assertEqual(code, "APP_APPROVAL_UNSUPPORTED")
        self.assertIn("does not support approvals", error)

    def test_legacy_deployment_token_is_not_app_policy_subject(self):
        h = self.app_handler("DENY")
        dep = {"kind": "deployment", "owner_id": "owner-1", "id": "deployment-1",
               "application_id": None}
        ok, error, code = h._app_policy_gate(dep, "http", "endpoint.call")
        self.assertTrue(ok)
        self.assertIsNone(code)

    def test_retry_binds_resource_and_context_with_distinct_audit_ids(self):
        h = handler("REQUIRE_APPROVAL")
        gate(h)
        gate(h)
        first, second = [item[1] for item in h.product.approvals]
        self.assertNotEqual(first["decision_id"], second["decision_id"])
        self.assertEqual(first["authorization_context"],
                         second["authorization_context"])
        bound = first["authorization_context"]
        self.assertEqual(bound["resource"], {"kind": "code"})
        self.assertEqual(bound["context"]["params"], {"code_sha256": "abc"})
        self.assertEqual(bound["subject"]["tenant_id"], "tenant-a")


if __name__ == "__main__":
    unittest.main()
