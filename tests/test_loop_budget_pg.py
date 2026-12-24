"""Concurrent Loop admission and exhaustion using a dedicated PostgreSQL DB."""
from concurrent.futures import ThreadPoolExecutor
import os
import unittest

from agentone import loop_budget
from agentone.product import ProductError
from provider.task_ledger import tenant_context
from tests import test_loop_policy_pg as fixtures


@unittest.skipUnless(os.environ.get("LEDGER_DSN"), "isolated PostgreSQL DSN required")
class LoopBudgetTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.LoopPolicyTests.setUpClass.__func__)
    setUp = fixtures.LoopPolicyTests.setUp
    gate = fixtures.LoopPolicyTests.gate

    def prepare(self):
        self.assertTrue(self.gate())
        self.product.start_turn(self.turn, self.job)
        self.fence = self.db.get(self.job)["fence_token"]
        with self.db._tx() as con:
            con.run("UPDATE loop_budgets SET model_limit=1,tool_limit=1 WHERE job_id=:j",
                    j=self.job)

    def reserve(self, dimension, identity, data=None, fence=None):
        with tenant_context(self.tenant):
            return loop_budget.reserve(
                self.product, self.job, self.fence if fence is None else fence,
                dimension, identity, data or {"request": identity})

    def test_concurrent_retries_debit_once_and_new_call_closes(self):
        self.prepare()
        for dimension in ("model", "tool"):
            with ThreadPoolExecutor(4) as pool:
                outcomes = list(pool.map(lambda _: self.reserve(dimension, "once"), range(4)))
            self.assertCountEqual(outcomes, ["admitted", "duplicate", "duplicate", "duplicate"])
            self.assertEqual(self.reserve(dimension, "once", {"other": 1}), "conflict")
        self.assertEqual(self.reserve("tool", "over", fence=self.fence-1), "inactive")
        self.assertEqual(self.reserve("tool", "over"), "tool")
        self.assertEqual(self.reserve("model", "later"), "inactive")
        summary = loop_budget.view(self.db, self.job)
        self.assertEqual((summary["model_used"], summary["tool_used"], summary["exhausted"]),
                         (1, 1, "tool"))
        self.assertEqual(self.product.get_turn(self.turn)["state"], "FAILED")
        self.assertEqual(self.db.get(self.job)["state"], "CANCELLED")

    def test_runtime_deadline_blocks_call_and_releases_recorded_resource(self):
        self.prepare()
        self.db.record_runtime(self.job, "container", "fixture-runtime", "worker", self.fence)
        with self.db._tx() as con:
            con.run("UPDATE loop_budgets SET deadline_at=clock_timestamp() WHERE job_id=:j",
                    j=self.job)
        loop_budget.expire_running(self.product)
        self.assertEqual(loop_budget.view(self.db, self.job)["exhausted"], "runtime")
        self.assertEqual(self.product.get_turn(self.turn)["error"], "Loop runtime budget exhausted")
        self.assertEqual(self.db.get(self.job)["release_state"], "PENDING")
        self.assertEqual(self.reserve("model", "later"), "inactive")

    def test_pause_resume_inherits_budget_and_waits_for_release(self):
        self.prepare()
        with self.db._tx() as con:
            con.run("UPDATE loop_budgets SET model_limit=3,tool_limit=3 WHERE job_id=:j",
                    j=self.job)
        self.assertEqual(self.reserve("model", "model-1"), "admitted")
        self.assertEqual(self.reserve("tool", "tool-1"), "admitted")
        self.db.record_runtime(self.job, "container", "fixture-runtime", "worker", self.fence)
        deadline = loop_budget.deadline(self.db, self.job)
        self.product.request_turn_pause(self.owner, self.turn)
        checkpoint = {"messages": [{"role": "user", "content": "fixture"}], "round": 1}
        with self.assertRaisesRegex(ProductError, "no longer active"):
            self.product.save_turn_checkpoint(
                self.job, checkpoint, 1, True, fence=self.fence-1)
        self.assertIs(self.product.save_turn_checkpoint(
            self.job, checkpoint, 1, False, fence=self.fence), True)
        self.assertEqual(self.product.save_turn_checkpoint(
            self.job, checkpoint, 2, True, fence=self.fence), "PAUSED")
        self.assertEqual(self.product.get_turn(self.turn)["state"], "PAUSED")
        self.assertFalse(self.product.finish_turn(self.turn, "FAILED"))
        self.assertEqual(self.db.get(self.job)["release_state"], "PENDING")
        self.assertIsNone(self.db.get(self.job)["owner"])
        with self.assertRaisesRegex(ProductError, "not released"):
            self.product.resume_turn(self.owner, self.turn)
        self.db.release_succeeded(self.job, "fixture-runtime")
        child = self.db.enqueue("code_tool", {"parent_job_id": self.job}, tenant=self.owner)
        child_fence = self.db.claim("tool-worker", job_id=child)["fence_token"]
        self.db.start(child, "tool-worker", child_fence)
        self.db.begin_effect(child, "run", "fixture", "tool-worker", child_fence)
        self.db.cancel_job(child, tenant=self.owner)
        with self.assertRaisesRegex(ProductError, "unresolved effects"):
            self.product.resume_turn(self.owner, self.turn)
        with self.db._tx() as con:
            con.run("UPDATE ledger_effects SET state='NOT_APPLIED' WHERE job_id=:j", j=child)
        source = self.turn

        def resume(_):
            with tenant_context(self.tenant):
                try:
                    return self.product.resume_turn(self.owner, source)
                except ProductError:
                    return None

        with ThreadPoolExecutor(2) as pool:
            resumed = [turn for turn in pool.map(resume, range(2)) if turn]
        self.assertEqual(len(resumed), 1)
        self.turn = resumed[0]["id"]
        self.payload = {**self.payload, "turn_id": self.turn}
        self.job = self.db.enqueue("agent_turn", self.payload, tenant=self.owner)
        self.product.attach_turn_job(self.turn, self.job)
        self.assertTrue(self.gate())
        self.product.start_turn(self.turn, self.job)
        self.fence = self.db.get(self.job)["fence_token"]
        self.assertEqual(loop_budget.deadline(self.db, self.job), deadline)
        summary = loop_budget.view(self.db, self.job)
        self.assertEqual((summary["model_used"], summary["tool_used"]), (1, 1))
        self.assertEqual(self.reserve("tool", "tool-1"), "duplicate")
        self.assertEqual(self.product.turn_resume_checkpoint(self.turn), checkpoint)
        self.assertTrue(self.product.cancel_endpoint_turn(self.owner, self.session, self.turn))
        with self.assertRaisesRegex(ProductError, "failed or paused"):
            self.product.resume_turn(self.owner, self.turn)

    def test_paused_turn_cannot_resume_after_expiry_or_cancellation(self):
        self.prepare()
        self.product.request_turn_pause(self.owner, self.turn)
        checkpoint = {"messages": [{"role": "user", "content": "fixture"}], "round": 0}
        self.assertEqual(self.product.save_turn_checkpoint(
            self.job, checkpoint, 1, True, fence=self.fence), "PAUSED")
        with self.db._tx() as con:
            con.run("UPDATE loop_budgets SET deadline_at=clock_timestamp() WHERE job_id=:j",
                    j=self.job)
        with self.assertRaisesRegex(ProductError, "budget exhausted"):
            self.product.resume_turn(self.owner, self.turn)
        self.assertTrue(self.product.cancel_endpoint_turn(self.owner, self.session, self.turn))
        self.assertFalse(self.product.cancel_endpoint_turn(self.owner, self.session, self.turn))
        with self.assertRaisesRegex(ProductError, "failed or paused"):
            self.product.resume_turn(self.owner, self.turn)
