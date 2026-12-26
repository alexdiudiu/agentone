"""v67 policy versions, decisions and approval binding (PostgreSQL).

Runs only against an independent *_test database; skipped without LEDGER_DSN.
"""
import os
import unittest

from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")


@unittest.skipUnless(DSN, "LEDGER_DSN not set; skipping v67 PG tests")
class PolicyPersistenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from agentone.policy import PolicyStore
        from agentone.product import ProductStore
        from agentone.store import PlatformStore
        cls.db = Ledger(DSN)
        ensure_test_database(cls.db.current_database())
        cls.db.init_schema(reset=True)
        PlatformStore(cls.db).init()
        cls.policies = PolicyStore(cls.db)
        cls.policies.init()
        cls.product = ProductStore(cls.db)
        cls.product.init()

    def test_versions_activation_and_evaluation(self):
        created = self.policies.create_version(
            "default", [{"effect": "deny", "tools": ["code"],
                         "reason": "code disabled"}],
            "deny code", "tester")
        self.assertEqual(created["revision"], 1)
        result = self.policies.evaluate(
            "default", action="tool.invoke", resource={"kind": "code"},
            subject={"roles": ["workload"]})
        self.assertEqual(result["decision"], "DENY")
        self.assertEqual(result["policy_version"], 1)

        second = self.policies.create_version(
            "default", [{"effect": "allow", "tools": ["code"]}],
            "allow code", "tester")
        self.assertEqual(second["revision"], 2)
        result = self.policies.evaluate(
            "default", action="tool.invoke", resource={"kind": "code"},
            subject={"roles": ["workload"]})
        self.assertEqual(result["decision"], "ALLOW")

        self.policies.activate("default", 1)
        active = self.policies.active("default")
        self.assertEqual(active["revision"], 1)

    def test_decisions_are_recorded(self):
        decision_id = self.policies.record_decision(
            tenant_id="default", owner_id="owner-1", job_id="job-1",
            subject={"roles": ["workload"]}, resource={"kind": "code"},
            action="tool.invoke", context={"params": {"code_sha256": "a"}},
            decision="DENY", reason="code disabled", policy_version=1,
            rule_id="r-code")
        recent = self.policies.recent_decisions("default", limit=5)
        self.assertIn(decision_id, [item["id"] for item in recent])

    def test_layers_have_independent_versions(self):
        tenant = "tenant-layers"
        loop_v1 = self.policies.create_version(
            tenant, [{"effect": "deny", "actions": ["loop.execute"],
                      "reason": "loop disabled"}],
            "loop deny", "tester", layer="loop")
        tool_v1 = self.policies.create_version(
            tenant, [{"effect": "allow", "tools": ["code"]}],
            "tool allow", "tester", layer="tool")
        self.assertEqual(self.policies.active(tenant, "loop")["revision"], 1)
        self.assertEqual(self.policies.active(tenant, "tool")["revision"], 1)
        self.assertEqual(self.policies.active(tenant, "app"), None)

        loop_v2 = self.policies.create_version(
            tenant, [{"effect": "allow", "actions": ["loop.execute"]}],
            "loop allow", "tester", layer="loop")
        self.assertEqual(loop_v2["revision"], 2)
        self.assertEqual(self.policies.active(tenant, "tool")["revision"], 1)

        result = self.policies.evaluate(
            tenant, layer="loop", action="loop.execute",
            resource={"kind": "loop"}, subject={"roles": ["workload"]})
        self.assertEqual(result["decision"], "ALLOW")
        self.assertEqual(result["layer"], "loop")
        tool = self.policies.evaluate(
            tenant, action="tool.invoke", resource={"kind": "code"},
            subject={"roles": ["workload"]})
        self.assertEqual(tool["decision"], "ALLOW")

    def test_decisions_carry_layer_and_filter(self):
        decision = self.policies.record_decision(
            tenant_id="default", owner_id="owner-1", job_id="job-2",
            subject={"roles": ["workload"]}, resource={"kind": "rag"},
            action="rag.query", context={"params": {"query_sha256": "b"}},
            decision="DENY", reason="rag disabled", policy_version=1,
            layer="tool")
        only_tool = self.policies.recent_decisions("default", layer="tool")
        self.assertIn(decision, [item["id"] for item in only_tool])
        only_loop = self.policies.recent_decisions("default", layer="loop")
        self.assertNotIn(decision, [item["id"] for item in only_loop])

    def test_app_layer_rejects_require_approval(self):
        from agentone.policy import PolicyError
        with self.assertRaises(PolicyError):
            self.policies.create_version(
                "tenant-app",
                [{"effect": "require_approval", "actions": ["endpoint.call"]}],
                "approval unsupported", "tester", layer="app")

    def test_app_layer_allow_and_deny(self):
        tenant = "tenant-app"
        version = self.policies.create_version(
            tenant, [
                {"effect": "allow", "actions": ["endpoint.result.read"]},
                {"effect": "deny", "actions": ["endpoint.call"],
                 "reason": "calls disabled"},
            ], "mixed app policy", "tester", layer="app")
        self.assertEqual(self.policies.active(tenant, "app")["revision"],
                         version["revision"])
        result = self.policies.evaluate(
            tenant, layer="app", action="endpoint.call",
            resource={"kind": "endpoint", "protocol": "http"},
            subject={"roles": ["application"]})
        self.assertEqual(result["decision"], "DENY")
        self.assertEqual(result["layer"], "app")
        read = self.policies.evaluate(
            tenant, layer="app", action="endpoint.result.read",
            resource={"kind": "endpoint", "protocol": "http"},
            subject={"roles": ["application"]})
        self.assertEqual(read["decision"], "ALLOW")

    def test_policy_sets_bindings_evaluation_and_pinning(self):
        tenant = "tenant-binding"
        baseline = self.policies.create_version(
            tenant, [{"effect": "allow", "actions": ["loop.execute"]}],
            "baseline allow", "tester", layer="loop")
        pset = self.policies.create_policy_set(
            tenant, "loop", "生产 Runtime 审批", "仅绑定 Runtime",
            [{"effect": "require_approval", "actions": ["loop.execute"],
              "reason": "runtime approval"}], "v1", "tester")
        self.assertEqual(pset["active"]["revision"], 1)
        binding = self.policies.bind_policy(
            tenant, "loop", pset["id"], "runtime", "dep-1", None, "tester")
        self.assertEqual(binding["target_kind"], "runtime")
        result = self.policies.evaluate(
            tenant, layer="loop", action="loop.execute",
            resource={"kind": "loop", "deployment_id": "dep-1"},
            subject={"roles": ["workload"]})
        self.assertEqual(result["decision"], "REQUIRE_APPROVAL")
        self.assertEqual(result["policy_set_id"], pset["id"])
        self.assertEqual(result["policy_set_version"], 1)
        self.assertEqual(result["policy_scope"], "binding:runtime")
        other = self.policies.evaluate(
            tenant, layer="loop", action="loop.execute",
            resource={"kind": "loop", "deployment_id": "dep-2"},
            subject={"roles": ["workload"]})
        self.assertEqual(other["decision"], "ALLOW")
        self.assertEqual(other["policy_version"], baseline["revision"])
        v2 = self.policies.create_policy_set_version(
            tenant, pset["id"], [{"effect": "deny", "actions": ["loop.execute"],
                                  "reason": "runtime deny"}], "v2", "tester")
        self.assertEqual(v2["revision"], 2)
        denied = self.policies.evaluate(
            tenant, layer="loop", action="loop.execute",
            resource={"kind": "loop", "deployment_id": "dep-1"},
            subject={"roles": ["workload"]})
        self.assertEqual(denied["decision"], "DENY")
        # Rebinding with a pinned revision keeps using r1 while r2 is active.
        self.policies.bind_policy(
            tenant, "loop", pset["id"], "runtime", "dep-1", 1, "tester")
        pinned = self.policies.evaluate(
            tenant, layer="loop", action="loop.execute",
            resource={"kind": "loop", "deployment_id": "dep-1"},
            subject={"roles": ["workload"]})
        self.assertEqual(pinned["decision"], "REQUIRE_APPROVAL")
        self.assertEqual(pinned["policy_set_version"], 1)
        bindings = self.policies.list_bindings(tenant, "loop")
        self.assertEqual(
            self.policies.current_binding(tenant, bindings[0]["id"]),
            (pset["id"], 1))
        explained = self.policies.evaluate(
            tenant, layer="loop", action="loop.execute",
            resource={"kind": "loop", "deployment_id": "dep-1"},
            subject={"roles": ["workload"]}, include_trace=True)
        self.assertEqual(len(explained["trace"]), 3)
        self.assertEqual(explained["trace"][2]["source"], "binding")
        self.assertEqual(explained["trace"][2]["policy_set_name"], "生产 Runtime 审批")
        updated = self.policies.update_policy_set(
            tenant, pset["id"], "生产 Runtime 审批（已更新）", "新说明")
        self.assertEqual(updated["name"], "生产 Runtime 审批（已更新）")
        self.assertEqual(updated["description"], "新说明")
        self.policies.activate_policy_set_version(tenant, pset["id"], 1)
        self.assertEqual(
            self.policies.get_policy_set(tenant, pset["id"])["active"]["revision"], 1)
        with self.assertRaises(Exception):
            self.policies.delete_policy_set(tenant, pset["id"])
        bindings = self.policies.list_bindings(tenant, "loop")
        self.assertEqual(len(bindings), 1)
        self.policies.unbind_policy(tenant, bindings[0]["id"])
        self.assertEqual(self.policies.list_bindings(tenant, "loop"), [])
        self.policies.delete_policy_set(tenant, pset["id"])
        self.assertIsNone(self.policies.get_policy_set(tenant, pset["id"]))

    def test_owner_filtered_policy_sets_mcp_tool_binding_and_decision_owner(self):
        import uuid
        tenant = "tenant-self-" + uuid.uuid4().hex[:8]
        admin_set = self.policies.create_policy_set(
            tenant, "tool", "管理员策略", "", [
                {"effect": "deny", "tools": ["mcp"], "actions": ["tool.invoke"],
                 "reason": "server deny"}], "v1", "admin", owner_id="admin-u")
        member_set = self.policies.create_policy_set(
            tenant, "tool", "成员策略", "", [
                {"effect": "require_approval", "tools": ["mcp"],
                 "actions": ["tool.invoke"], "reason": "member tool approval"}],
            "v1", "member", owner_id="member-u")
        self.assertEqual(
            [x["id"] for x in self.policies.list_policy_sets(
                tenant, "tool", owner_id="member-u")], [member_set["id"]])
        self.assertEqual(len(self.policies.list_policy_sets(tenant, "tool")), 2)
        self.assertEqual(
            self.policies.get_policy_set(tenant, member_set["id"])["owner_id"], "member-u")
        server_binding = self.policies.bind_policy(
            tenant, "tool", admin_set["id"], "mcp", "srv-1", None, "admin",
            owner_id="admin-u")
        tool_binding = self.policies.bind_policy(
            tenant, "tool", member_set["id"], "mcp", "srv-2", None, "member",
            owner_id="member-u", target_detail="get_ticket")
        self.assertEqual(tool_binding["target_detail"], "get_ticket")
        self.assertEqual(
            self.policies.get_binding_for_target(
                tenant, "tool", "mcp", "srv-2", "get_ticket")["id"],
            tool_binding["id"])
        denied = self.policies.evaluate(
            tenant, layer="tool", action="tool.invoke",
            resource={"kind": "mcp", "server_id": "srv-1", "tool": "other",
                      "mode": "external"},
            subject={"roles": ["workload"]})
        self.assertEqual(denied["decision"], "DENY")
        approved = self.policies.evaluate(
            tenant, layer="tool", action="tool.invoke",
            resource={"kind": "mcp", "server_id": "srv-2", "tool": "get_ticket",
                      "mode": "external"},
            subject={"roles": ["workload"]}, include_trace=True)
        self.assertEqual(approved["decision"], "REQUIRE_APPROVAL")
        self.assertEqual(approved["binding_target_detail"], "get_ticket")
        binding_traces = [t for t in approved["trace"] if t["source"] == "binding"]
        self.assertEqual(len(binding_traces), 1)
        self.assertEqual(binding_traces[0]["target_detail"], "get_ticket")
        other_tool = self.policies.evaluate(
            tenant, layer="tool", action="tool.invoke",
            resource={"kind": "mcp", "server_id": "srv-2", "tool": "other",
                      "mode": "external"},
            subject={"roles": ["workload"]})
        self.assertEqual(other_tool["decision"], "ALLOW")
        # Same server can carry both a service-level and a tool-level binding.
        self.policies.bind_policy(
            tenant, "tool", member_set["id"], "mcp", "srv-2", None, "member",
            owner_id="member-u")
        srv2_bindings = [b for b in self.policies.list_bindings(tenant, "tool")
                         if b["target_id"] == "srv-2"]
        self.assertEqual(len(srv2_bindings), 2)
        self.assertEqual(
            self.policies.current_binding(tenant, tool_binding["id"]),
            (member_set["id"], 1))
        self.policies.unbind_policy(tenant, tool_binding["id"])
        self.assertIsNone(self.policies.current_binding(tenant, tool_binding["id"]))
        # Owner-scoped decisions for member self-service views.
        d1 = self.policies.record_decision(
            tenant_id=tenant, owner_id="member-u", job_id=None,
            subject={}, resource={}, action="tool.invoke", context={},
            decision="ALLOW", reason="ok", policy_version=None, layer="tool")
        self.policies.record_decision(
            tenant_id=tenant, owner_id="admin-u", job_id=None,
            subject={}, resource={}, action="tool.invoke", context={},
            decision="ALLOW", reason="ok", policy_version=None, layer="tool")
        own = self.policies.recent_decisions(tenant, layer="tool", owner_id="member-u")
        self.assertEqual([d["id"] for d in own], [d1])

    def test_approval_binding_changes_with_parameters(self):
        decision = self.policies.evaluate(
            "default", action="tool.invoke", resource={"kind": "code"},
            subject={"roles": ["workload"]})
        params = {"kind": "code_tool", "code_sha256": "abc"}
        first = self.product.create_tool_approval(
            "owner-1", "job-1", "code", params,
            decision_id="decision-1", policy_version=1,
            reason="needs review")
        again = self.product.create_tool_approval(
            "owner-1", "job-1", "code", params,
            decision_id="decision-1", policy_version=1,
            reason="needs review")
        self.assertEqual(first["id"], again["id"])
        changed = self.product.create_tool_approval(
            "owner-1", "job-1", "code",
            {"kind": "code_tool", "code_sha256": "def"},
            decision_id="decision-1", policy_version=1,
            reason="needs review")
        self.assertNotEqual(first["id"], changed["id"])

    def test_approval_retry_reuses_live_binding_not_random_decision(self):
        params = {"code_sha256": "retry-code"}
        context = {"resource": {"kind": "code", "mode": "managed"},
                   "context": {"image": "example/code:v1"}}

        def request(decision_id, **overrides):
            args = dict(decision_id=decision_id, policy_version=3,
                        reason="review", layer="tool",
                        authorization_context=context)
            args.update(overrides)
            return self.product.create_tool_approval(
                "owner-retry", "direct-retry", "code", params, **args)

        first = request("decision-retry-1")
        self.assertEqual(first["id"], request("decision-retry-2")["id"])
        self.product.decide_tool_approval(
            "owner-retry", first["id"], "approve", "tester")
        again = request("decision-retry-3")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(again["state"], "APPROVED")
        self.assertNotEqual(first["id"], request(
            "decision-new-policy", policy_version=4)["id"])
        self.assertNotEqual(first["id"], request(
            "decision-new-image", authorization_context={
                **context, "context": {"image": "example/code:v2"}})["id"])
        with self.db._tx() as con:
            con.run("""UPDATE tool_approvals
                          SET created_at=now()-interval '100 years'
                        WHERE id=:i""", i=first["id"])
        self.assertNotEqual(first["id"], request("decision-expired")["id"])

    def test_concurrent_approval_retries_create_one_request(self):
        from concurrent.futures import ThreadPoolExecutor

        def request(index):
            return self.product.create_tool_approval(
                "owner-concurrent", "direct-concurrent", "code",
                {"code_sha256": "same"}, decision_id="decision-" + str(index),
                policy_version=1, layer="tool", reason="review")

        with ThreadPoolExecutor(max_workers=4) as pool:
            approvals = list(pool.map(request, range(4)))
        self.assertEqual(len({row["id"] for row in approvals}), 1)


if __name__ == "__main__":
    unittest.main()
