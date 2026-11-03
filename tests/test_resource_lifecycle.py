import json
import unittest
from pathlib import Path
from unittest.mock import patch

from provider.agent_domain import AgentDomain, Quota
from provider.db import Conflict, Store
from provider.infra_control import InfraControl
from provider.resource_reaper import ResourceReaper
from provider.worker import Worker
from tests import test_resource_ledger as fixtures
from tests.test_provider_core import REQUEST


class MainAdapter:
    id = 'main-test'

    def __init__(self, callback=None):
        self.callback = callback
        self.destroyed = []

    def create(self, lease):
        return self

    def start(self):
        pass

    def put_file(self, *args):
        pass

    def start_job(self, *args):
        if self.callback:
            self.callback()
        return 'job-test'

    def job_state(self, *args):
        return {'Running': False, 'ExitCode': 0}

    def get_file(self, *args):
        return b'{}'

    def destroy(self, lease):
        self.destroyed.append(lease['id'])


class CleanupAdapter:
    def __init__(self, result=None):
        self.result = result if result is not None else {'absent': True, 'creation_settled': True}
        self.calls = []

    def reconcile_and_destroy(self, row):
        self.calls.append(row)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class ResourceLifecycleTests(unittest.TestCase):
    setUp = fixtures.ResourceLedgerTests.setUp
    tearDown = fixtures.ResourceLedgerTests.tearDown
    configure = fixtures.ResourceLedgerTests.configure
    reserve = fixtures.ResourceLedgerTests.reserve

    def claimed(self):
        row = self.reserve()
        return self.ledger.claim_create(row['id'])

    def worker(self, cleanup=None, main=None):
        return Worker(self.store, main or MainAdapter(), Path(__file__).resolve().parents[1]/'validation/p0/workload',
                      capability_adapters={('container', 'browser'): cleanup} if cleanup else None)

    def test_cancel_finally_cleans_children_and_main(self):
        row = self.claimed()
        cleanup = CleanupAdapter()
        main = MainAdapter(lambda: self.store.cancel(self.execution))
        self.worker(cleanup, main).run_one(self.store.query('SELECT * FROM infra_executions')[0], self.parent)
        self.assertEqual(self.store.query('SELECT state FROM infra_executions')[0]['state'], 'CANCELED')
        self.assertEqual(cleanup.calls[0]['instance_name'], row['instance_name'])
        self.assertEqual(main.destroyed, [self.parent['id']])
        self.assertEqual(self.ledger.pending(), [])

    def test_lease_timeout_cleans_children_and_keeps_timeout_result(self):
        self.claimed()
        self.parent['expires_at'] = 0
        cleanup = CleanupAdapter()
        self.worker(cleanup).run_one(self.store.query('SELECT * FROM infra_executions')[0], self.parent)
        self.assertEqual(self.store.query('SELECT state FROM runtime_jobs')[0]['state'], 'TIMED_OUT')
        self.assertEqual(self.store.query('SELECT error FROM infra_executions')[0]['error'], 'LEASE_EXPIRED')
        self.assertEqual(self.ledger.pending(), [])

    def test_execution_timeout_and_worker_stop_also_reclaim_children(self):
        self.claimed()
        with patch('provider.worker.time.monotonic', side_effect=[0, 301]):
            self.worker(CleanupAdapter()).run_one(self.store.query('SELECT * FROM infra_executions')[0], self.parent)
        self.assertEqual(self.store.query('SELECT error FROM infra_executions')[0]['error'], 'EXECUTION_TIMEOUT')
        self.assertEqual(self.ledger.pending(), [])

    def test_worker_stop_reclaims_children(self):
        self.claimed()
        worker = self.worker(CleanupAdapter())
        worker.stopping = True
        worker.run_one(self.store.query('SELECT * FROM infra_executions')[0], self.parent)
        self.assertEqual(self.store.query('SELECT error FROM infra_executions')[0]['error'], 'WORKER_STOPPED')
        self.assertEqual(self.ledger.pending(), [])

    def test_unexpected_reaper_failure_still_reclaims_main_and_keeps_child(self):
        self.claimed()
        main = MainAdapter()
        worker = self.worker(main=main)
        with patch.object(worker.resource_reaper, 'release_execution', side_effect=RuntimeError('private-token-secret')):
            with self.assertLogs('provider.worker', level='WARNING') as logs:
                self.assertFalse(worker.release(self.parent, 'TEST'))
        self.assertNotIn('private-token', str(logs.output))
        self.assertEqual(main.destroyed, [self.parent['id']])
        self.assertEqual(self.ledger.pending()[0]['state'], 'CREATING')

    def test_child_failure_does_not_replace_success_or_block_main_cleanup(self):
        self.claimed()
        cleanup = CleanupAdapter(RuntimeError('private-token-secret'))
        main = MainAdapter()
        self.worker(cleanup, main).run_one(self.store.query('SELECT * FROM infra_executions')[0], self.parent)
        self.assertEqual(self.store.query('SELECT state FROM infra_executions')[0]['state'], 'SUCCEEDED')
        self.assertEqual(self.store.query('SELECT state FROM runtime_leases')[0]['state'], 'RELEASED')
        self.assertEqual(self.ledger.pending()[0]['state'], 'CLEANUP_FAILED')
        self.assertEqual(main.destroyed, [self.parent['id']])
        self.assertNotIn('private-token', json.dumps(self.store.query('SELECT * FROM events')))

    def test_worker_restart_reconciles_child_after_main_already_released(self):
        row = self.claimed()
        self.store.transition(self.execution, 'FAILED', 'ORIGINAL_FAILURE')
        self.store.set_lease(self.parent['id'], 'RELEASED')
        cleanup = CleanupAdapter()
        restarted = Store(self.tmp.name)
        Worker(restarted, MainAdapter(), capability_adapters={('container','browser'): cleanup}).recover()
        self.assertEqual(cleanup.calls[0]['instance_name'], row['instance_name'])
        self.assertEqual(self.ledger.pending(), [])
        self.assertEqual(self.store.query('SELECT error FROM infra_executions')[0]['error'], 'ORIGINAL_FAILURE')

    def test_worker_restart_fails_unknown_job_then_releases_all_resources(self):
        self.claimed()
        cleanup = CleanupAdapter()
        self.worker(cleanup).recover()
        self.assertEqual(self.store.query('SELECT error FROM infra_executions')[0]['error'], 'WORKER_RESTARTED')
        self.assertEqual(self.ledger.pending(), [])

    def test_missing_child_adapter_never_uses_main_destroy_for_child(self):
        self.claimed()
        main = MainAdapter()
        self.worker(main=main).recover()
        self.assertEqual(main.destroyed, [self.parent['id']])
        self.assertEqual(self.ledger.pending()[0]['state'], 'CLEANUP_FAILED')
        self.assertEqual(self.store.capacity()['reserved'], {'active':1,'cpu':1,'memory_mb':256})
        self.assertEqual(self.store.capacity()['cleanup_failed'], 1)
        self.store.submit('user-a', REQUEST, 'queued')
        self.assertIsNone(self.store.admit())
        self.worker(CleanupAdapter()).recover()
        self.assertIsNotNone(self.store.admit())

    def test_intent_can_be_reclaimed_without_adapter_and_retry_is_quiet(self):
        self.reserve()
        reaper = ResourceReaper(self.store)
        self.assertTrue(reaper.release_execution(self.execution))
        events = self.store.query('SELECT * FROM events')
        self.assertTrue(reaper.release_execution(self.execution))
        self.assertEqual(events, self.store.query('SELECT * FROM events'))

    def test_invalid_unsettled_or_still_present_receipts_keep_capacity(self):
        row = self.claimed()
        for result in [None, {}, {'absent':1,'creation_settled':True}, {'absent':True,'creation_settled':False}, {'absent':False,'creation_settled':True}]:
            adapter = CleanupAdapter()
            adapter.result = result
            self.assertFalse(ResourceReaper(self.store, {('container','browser'): adapter}).release_execution(self.execution))
            self.assertEqual(self.ledger.pending()[0]['state'], 'CLEANUP_FAILED')
        self.assertEqual(self.ledger.pending()[0]['id'], row['id'])

    def test_subresources_count_toward_global_budget_without_extra_task_slot(self):
        with patch('provider.planner.budget', return_value={'max_active':1,'cpu':self.parent['cpu'],'memory_mb':3072,'per_user':1,'per_backend':1}):
            with self.assertRaises(Quota):
                self.reserve()
        self.reserve()
        self.assertEqual(self.store.capacity()['reserved']['active'], 2)
        self.assertEqual(self.store.capacity()['reserved']['cpu'], self.parent['cpu']+1)
        self.assertEqual(self.store.capacity()['by_provider']['container'], 2)

    def test_disabled_backend_blocks_reserve_and_create_but_not_cleanup(self):
        row = self.reserve()
        with patch.dict('os.environ', {'PROVIDER_DISABLED_BACKENDS':'container'}):
            with self.assertRaises(Conflict):
                self.ledger.claim_create(row['id'])
            self.assertTrue(ResourceReaper(self.store).release_execution(self.execution))
            with self.assertRaises(Conflict):
                self.reserve('new')

    def test_workspace_busy_and_provider_disable_include_orphan_child(self):
        self.claimed()
        with self.store.tx() as con:
            con.execute("UPDATE infra_executions SET request_json=json_set(request_json,'$._agent.workspace_id','workspace-test')")
            con.execute("UPDATE infra_providers SET config_ref='local-lab'")
        self.store.transition(self.execution, 'FAILED')
        self.store.set_lease(self.parent['id'], 'RELEASED')
        self.store.seed_users({'operator': {'role':'user','token':'o'*40,'grants':['platform:manage']}})
        control = InfraControl(self.store, lambda kinds: {k:{'ok':True,'managed_instances':0} for k in kinds})
        control.provider_action('operator','p',{'action':'drain','expected_revision':1},'drain')
        with self.store.tx() as con:
            self.assertTrue(AgentDomain.busy(con, 'workspace-test'))
            self.assertEqual(InfraControl.unreleased(con, ['container']), 1)
        with self.assertRaises(Conflict):
            control.provider_action('operator','p',{'action':'disable','expected_revision':2},'disable')
        self.worker(CleanupAdapter()).recover()
        self.assertEqual(control.provider_action('operator','p',{'action':'disable','expected_revision':2},'disable')['state'], 'DISABLED')
        with self.store.tx() as con:
            self.assertFalse(AgentDomain.busy(con, 'workspace-test'))
