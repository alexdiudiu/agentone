import concurrent.futures
import json
import tempfile
import unittest
from unittest.mock import patch

from provider.db import Store
from provider.planner import PlanningError, plan

REQ = {'runtime_kind': 'auto', 'required_isolation': 'any', 'timeout_seconds':30, 'startup_delay_seconds':0}


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.init()
        self.store.seed_users({'a': {'token':'a'*40,'role':'user'}, 'b':{'token':'b'*40,'role':'user'}})

    def tearDown(self):
        self.tmp.cleanup()

    def submit(self, key, **changes):
        return self.store.submit('a', {**REQ, **changes}, key)

    def test_pre_p4_idempotency_survives_new_default_constraint(self):
        old = {'runtime_kind':'container','timeout_seconds':30,'startup_delay_seconds':0}
        eid = self.store.submit('a', old, 'pre-p4-retry')
        self.assertEqual(self.store.submit('a', {**old,'required_isolation':'any'}, 'pre-p4-retry'), eid)
        from provider.db import Conflict
        with self.assertRaises(Conflict):
            self.store.submit('a', {**old,'required_isolation':'dedicated_kernel'}, 'pre-p4-retry')

    def test_auto_constraints_manual_conflicts_and_candidate_evidence(self):
        for constraint, kind in [('any','container'), ('dedicated_kernel','microvm'), ('full_system','vm')]:
            actual = plan({**REQ, 'required_isolation':constraint})
            self.assertEqual(actual['runtime_kind'], kind)
            self.assertEqual(len(actual['candidates']),3)
        with self.assertRaises(PlanningError):
            plan({**REQ,'runtime_kind':'container','required_isolation':'dedicated_kernel'})
        with self.assertRaises(PlanningError):
            plan({**REQ,'runtime_kind':'microvm','required_isolation':'full_system'})

    def test_disabled_candidates_filter_but_pinned_plan_never_reroutes(self):
        with patch.dict('os.environ', {'PROVIDER_DISABLED_BACKENDS':'microvm'}):
            actual=plan({**REQ,'required_isolation':'dedicated_kernel'})
            self.assertEqual(actual['runtime_kind'],'vm')
            self.assertEqual(actual['candidates'][1]['excluded_reason'],'disabled_by_operator')
        eid=self.submit('fixed')
        with patch.dict('os.environ', {'PROVIDER_DISABLED_BACKENDS':'container'}):
            self.assertIsNone(self.store.admit())
        row=self.store.query('SELECT state,error,request_json FROM infra_executions WHERE id=?',(eid,))[0]
        self.assertEqual(row['error'],'PROVIDER_DISABLED')
        self.assertEqual(json.loads(row['request_json'])['_plan']['runtime_kind'],'container')
        self.assertEqual(self.store.query('SELECT * FROM runtime_leases'),[])
        with patch.dict('os.environ', {'PROVIDER_DISABLED_BACKENDS':'container,microvm,vm'}):
            with self.assertRaises(PlanningError):
                plan(REQ)

    def test_budget_queue_reason_deduplicates_and_recovers_without_replanning(self):
        eid=self.submit('memory',required_isolation='dedicated_kernel')
        with patch.dict('os.environ', {'PROVIDER_MEMORY_BUDGET_MB':'768'}):
            self.assertIsNone(self.store.admit())
            self.assertIsNone(self.store.admit())
        events=self.store.query("SELECT detail FROM events WHERE kind='QUEUE_BLOCKED'")
        self.assertEqual(events,[{'detail':'PLAN_EXCEEDS_TASK_BUDGET'}])
        _, lease=self.store.admit()
        self.assertEqual(lease['provider'],'microvm')
        self.assertEqual(self.store.capacity()['reserved'],{'active':1,'cpu':2,'memory_mb':2000})

    def test_concurrent_admission_counts_cleanup_failed_reservation(self):
        for i in range(8): self.submit(str(i))
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            rows=list(pool.map(lambda _: self.store.admit(),range(8)))
        selected=[r for r in rows if r]
        self.assertEqual(len(selected),1)
        lease=selected[0][1]
        self.store.set_lease(lease['id'],'CLEANUP_FAILED',error='controlled')
        self.assertIsNone(self.store.admit())
        self.assertEqual(self.store.capacity()['cleanup_failed'],1)
        self.store.set_lease(lease['id'],'RELEASED')
        self.assertIsNotNone(self.store.admit())

    def test_resource_user_and_backend_checks_inside_same_admission(self):
        # Exercise ledger rules independently; production still has max_active=1.
        limits={'max_active':3,'cpu':3,'memory_mb':1024,'per_user':3,'per_backend':3}
        self.submit('first',required_isolation='full_system')
        self.submit('second')
        with patch('provider.planner.budget',return_value=limits):
            _, first=self.store.admit()
            self.assertIsNone(self.store.admit())
            self.assertEqual(self.store.query("SELECT detail FROM events WHERE kind='QUEUE_BLOCKED'")[-1]['detail'],'RESOURCE_BUDGET')
            limits['memory_mb']=3072; limits['per_user']=1
            self.assertIsNone(self.store.admit())
            self.assertEqual(self.store.query("SELECT detail FROM events WHERE kind='QUEUE_BLOCKED'")[-1]['detail'],'USER_CAPACITY')
            limits['per_user']=3;limits['per_backend']=1
            # Second is container, so backend limit allows it while first VM remains.
            _, second=self.store.admit()
            self.submit('third')
            self.assertIsNone(self.store.admit())
            self.assertEqual(self.store.query("SELECT detail FROM events WHERE kind='QUEUE_BLOCKED'")[-1]['detail'],'PROVIDER_CAPACITY')
