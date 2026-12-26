"""v67 policy rule evaluation (local, no database)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone.policy import PolicyError, evaluate_rules, normalize_rules


def eval_with(rules, kind="code", action="tool.invoke", roles=("workload",),
              resource_extra=None, context=None, extra_subject=None):
    resource = dict({"kind": kind}, **(resource_extra or {}))
    subject = dict({"roles": list(roles)}, **(extra_subject or {}))
    return evaluate_rules(rules, action=action, resource=resource,
                          subject=subject, context=context)


class PolicyRuleTests(unittest.TestCase):
    def test_deny_wins_over_allow(self):
        result = eval_with({"rules": [
            {"effect": "allow", "tools": ["code"]},
            {"effect": "deny", "tools": ["code"], "reason": "code disabled"},
        ]})
        self.assertEqual(result["decision"], "DENY")
        self.assertEqual(result["reason"], "code disabled")

    def test_require_approval_wins_over_allow(self):
        result = eval_with({"rules": [
            {"effect": "allow", "tools": ["*"]},
            {"effect": "require_approval", "tools": ["browser"]},
        ]}, kind="browser")
        self.assertEqual(result["decision"], "REQUIRE_APPROVAL")

    def test_tool_and_action_and_role_filters(self):
        rules = {"rules": [
            {"effect": "deny", "tools": ["browser"], "actions": ["tool.read"]},
            {"effect": "deny", "tools": ["browser"], "actions": ["tool.invoke"],
             "roles": ["user"]},
        ]}
        self.assertEqual(eval_with(rules, kind="browser",
                                   action="tool.read")["decision"], "DENY")
        self.assertIsNone(eval_with(rules, kind="browser"))
        self.assertEqual(eval_with(rules, kind="browser", roles=["user"])
                         ["decision"], "DENY")
        self.assertIsNone(eval_with(rules, kind="code"))

    def test_no_match_returns_none(self):
        self.assertIsNone(eval_with({"rules": [
            {"effect": "deny", "tools": ["browser"]}]}))

    def test_invalid_effect_is_rejected(self):
        with self.assertRaises(PolicyError):
            normalize_rules([{"effect": "audit"}])

    def test_rule_count_is_bounded(self):
        with self.assertRaises(PolicyError):
            normalize_rules([{"effect": "allow"}] * 201)

    def test_when_conditions_match_resource_attributes(self):
        rules = {"rules": [
            {"effect": "deny", "tools": ["mcp"],
             "when": {"resource.mode": "external"}},
            {"effect": "require_approval", "tools": ["code"],
             "when": {"context.image": {"prefix": "docker.io/agentone/"}}},
            {"effect": "deny", "tools": ["rag"],
             "when": {"context.result_count": {"gte": 100}}},
        ]}
        self.assertEqual(eval_with(rules, kind="mcp",
                                   resource_extra={"mode": "external"},
                                   action="tool.invoke")["decision"], "DENY")
        self.assertIsNone(eval_with(rules, kind="mcp",
                                    resource_extra={"mode": "builtin"}))
        self.assertEqual(eval_with(
            rules, kind="code",
            context={"image": "docker.io/agentone/code:1"})["decision"],
            "REQUIRE_APPROVAL")
        self.assertIsNone(eval_with(
            rules, kind="code", context={"image": "registry.example/x:1"}))
        self.assertEqual(eval_with(rules, kind="rag",
                                   action="rag.query",
                                   context={"result_count": 120})["decision"],
                         "DENY")
        self.assertIsNone(eval_with(rules, kind="rag", action="rag.query",
                                    context={"result_count": 10}))

    def test_resource_and_agent_scoped_rules(self):
        rules = {"rules": [
            {"effect": "deny", "tools": ["code"],
             "when": {"subject.agent_id": {"in": ["agent-a"]},
                      "resource.deployment_id": {"in": ["dep-1"]}}},
            {"effect": "require_approval", "tools": ["browser"],
             "when": {"subject.application_id": {"in": ["app-1"]}}},
            {"effect": "deny", "actions": ["endpoint.call"],
             "when": {"resource.protocol": {"in": ["mcp"]},
                      "resource.deployment_id": {"in": ["dep-2"]}}},
        ]}
        self.assertEqual(eval_with(
            rules, kind="code", resource_extra={"deployment_id": "dep-1"},
            extra_subject={"agent_id": "agent-a"})["decision"], "DENY")
        self.assertIsNone(eval_with(
            rules, kind="code", resource_extra={"deployment_id": "dep-2"},
            extra_subject={"agent_id": "agent-a"}))
        self.assertIsNone(eval_with(
            rules, kind="code", resource_extra={"deployment_id": "dep-1"},
            extra_subject={"agent_id": "agent-b"}))
        self.assertEqual(eval_with(
            rules, kind="browser", extra_subject={"application_id": "app-1"})["decision"],
            "REQUIRE_APPROVAL")
        self.assertIsNone(eval_with(rules, kind="browser",
                                    extra_subject={"application_id": "app-2"}))
        self.assertEqual(eval_with(
            rules, kind="endpoint", action="endpoint.call",
            resource_extra={"deployment_id": "dep-2", "protocol": "mcp"},
            roles=("application",))["decision"], "DENY")
        self.assertIsNone(eval_with(
            rules, kind="endpoint", action="endpoint.call",
            resource_extra={"deployment_id": "dep-2", "protocol": "http"},
            roles=("application",)))

    def test_when_condition_rejects_bad_operator(self):
        with self.assertRaises(PolicyError):
            normalize_rules([{"effect": "deny",
                              "when": {"resource.mode": {"regex": "x"}}}])


class PolicyStoreDecisionTests(unittest.TestCase):
    """PolicyStore.evaluate's legacy-approval fallback needs no database for
    the default branches; an active policy is mocked in."""

    def store(self):
        from agentone.policy import PolicyStore
        store = PolicyStore(None)
        store.active_pair = lambda tenant, layer: ({}, {})
        return store

    def test_default_allow_and_legacy_approval(self):
        store = self.store()
        allow = store.evaluate("tenant-a", action="tool.invoke",
                               resource={"kind": "code"},
                               subject={"roles": ["workload"]})
        self.assertEqual(allow["decision"], "ALLOW")
        need = store.evaluate("tenant-a", action="tool.invoke",
                              resource={"kind": "code"},
                              subject={"roles": ["workload"]},
                              legacy_approval=True)
        self.assertEqual(need["decision"], "REQUIRE_APPROVAL")
        self.assertEqual(need["source"], "legacy")

    def test_binding_target_matching(self):
        from agentone.policy import PolicyStore
        m = PolicyStore._binding_matches
        self.assertTrue(m("workspace", "user-1", {"owner_id": "user-1"}, {}))
        self.assertFalse(m("workspace", "user-1", {"owner_id": "user-2"}, {}))
        self.assertTrue(m("agent", "agent-1", {"agent_id": "agent-1"}, {}))
        self.assertTrue(m("runtime", "dep-1", {}, {"deployment_id": "dep-1"}))
        self.assertTrue(m("runtime", "dep-1", {"deployment_id": "dep-1"}, {}))
        self.assertTrue(m("application", "app-1", {"application_id": "app-1"}, {}))
        self.assertTrue(m("mcp", "srv-1", {}, {"kind": "mcp", "server_id": "srv-1"}))
        self.assertTrue(m("mcp", "srv-1", {}, {"kind": "mcp", "server": "srv-1"}))
        self.assertFalse(m("mcp", "srv-1", {}, {"kind": "code", "server_id": "srv-1"}))
        self.assertFalse(m("mcp", "srv-1", {}, {"kind": "mcp", "server_id": "srv-2"}))
        self.assertTrue(m("mcp", "srv-1", {}, {"kind": "mcp", "server_id": "srv-1", "tool": "get_ticket"}, "get_ticket"))
        self.assertFalse(m("mcp", "srv-1", {}, {"kind": "mcp", "server_id": "srv-1", "tool": "other"}, "get_ticket"))
        self.assertTrue(m("mcp", "srv-1", {}, {"kind": "mcp", "server_id": "srv-1", "tool": "other"}, None))

    def test_bound_policy_stricter_than_baseline_and_pinned_metadata(self):
        store = self.store()
        store.active_pair = lambda tenant, layer: (
            {}, {"revision": 3, "rules": [{"effect": "allow"}]})
        bound_rules = [{"effect": "require_approval", "reason": "runtime policy"}]
        store.bound_policies = lambda tenant, layer, subject, resource: [
            {"binding_id": "pbind-1", "target_kind": "runtime", "target_id": "dep-1",
             "set_id": "pset-1", "name": "生产 Runtime", "layer": "loop",
             "revision": 2, "rules": bound_rules}]
        result = store.evaluate(
            "tenant-a", layer="loop", action="loop.execute",
            resource={"kind": "loop", "deployment_id": "dep-1"},
            subject={"roles": ["workload"]}, include_trace=True)
        self.assertEqual(result["decision"], "REQUIRE_APPROVAL")
        self.assertEqual(len(result["trace"]), 3)
        self.assertEqual(result["trace"][0]["source"], "platform")
        self.assertEqual(result["trace"][1]["source"], "tenant")
        self.assertEqual(result["trace"][2]["source"], "binding")
        self.assertEqual(result["trace"][2]["policy_set_name"], "生产 Runtime")
        self.assertTrue(result["trace"][2]["match"])
        self.assertEqual(result["reason"], "runtime policy")
        self.assertEqual(result["policy_scope"], "binding:runtime")
        self.assertEqual(result["policy_set_id"], "pset-1")
        self.assertEqual(result["policy_set_version"], 2)
        self.assertEqual(result["binding_target_kind"], "runtime")
        # Baseline allow cannot loosen a stricter bound deny; platform deny wins.
        store.bound_policies = lambda tenant, layer, subject, resource: [
            {"binding_id": "pbind-2", "target_kind": "workspace", "target_id": "u1",
             "set_id": "pset-2", "name": "空间拒绝", "layer": "loop",
             "revision": 1, "rules": [{"effect": "deny", "reason": "workspace deny"}]}]
        store.active_pair = lambda tenant, layer: (
            {"revision": 1, "rules": [{"effect": "allow"}]},
            {"revision": 4, "rules": [{"effect": "require_approval"}]})
        result = store.evaluate("tenant-a", layer="loop", action="loop.execute",
                                resource={"kind": "loop"}, subject={"roles": ["workload"]})
        self.assertEqual(result["decision"], "DENY")
        self.assertEqual(result["reason"], "workspace deny")
        self.assertEqual(result["policy_set_name"], "空间拒绝")
        # A looser bound allow does not override baseline require_approval.
        store.bound_policies = lambda tenant, layer, subject, resource: [
            {"binding_id": "pbind-3", "target_kind": "runtime", "target_id": "dep-1",
             "set_id": "pset-3", "name": "允许", "layer": "loop",
             "revision": 1, "rules": [{"effect": "allow"}]}]
        store.active_pair = lambda tenant, layer: (
            {}, {"revision": 4, "rules": [{"effect": "require_approval",
                                            "reason": "baseline approval"}]})
        result = store.evaluate("tenant-a", layer="loop", action="loop.execute",
                                resource={"kind": "loop"}, subject={"roles": ["workload"]})
        self.assertEqual(result["decision"], "REQUIRE_APPROVAL")
        self.assertEqual(result["reason"], "baseline approval")
        self.assertEqual(result["policy_scope"], "tenant")

    def test_most_restrictive_scope_and_both_revisions(self):
        store = self.store()
        for p, t, expected, winner in [
                ("deny", "allow", "DENY", "platform"),
                ("allow", "deny", "DENY", "tenant"),
                ("require_approval", "allow", "REQUIRE_APPROVAL", "platform"),
                ("allow", "require_approval", "REQUIRE_APPROVAL", "tenant")]:
            store.active_pair = lambda tenant, layer: (
                {"revision": 2, "rules": [{"effect": p}]},
                {"revision": 5, "rules": [{"effect": t}]})
            decision = store.evaluate("tenant-a", action="tool.invoke",
                                      resource={"kind": "code"}, subject={})
            self.assertEqual(decision["decision"], expected)
            self.assertEqual(decision["policy_scope"], winner)
            self.assertEqual(decision["platform_policy_version"], 2)
            self.assertEqual(decision["policy_version"], 5)


if __name__ == "__main__":
    unittest.main()
