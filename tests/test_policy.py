"""v67 policy rule evaluation (local, no database)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from agentone.policy import PolicyError, evaluate_rules, normalize_rules


def eval_with(rules, kind="code", action="tool.invoke", roles=("workload",),
              resource_extra=None, context=None):
    resource = dict({"kind": kind}, **(resource_extra or {}))
    return evaluate_rules(rules, action=action, resource=resource,
                          subject={"roles": list(roles)}, context=context)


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
