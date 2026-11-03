import concurrent.futures
import json
import tempfile
import time
import unittest
from unittest.mock import patch

from provider.db import Conflict, Store
from provider.infra_configuration import catalog
from provider.infra_control import InfraControl
from provider.products import Denied
from provider.planner import PlanningError


class InfrastructureControlTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.init()
        self.store.seed_users({'operator': {'role': 'user', 'token': 'o'*40, 'grants': ['platform:manage']}})
        self.probes = []
        def probe(kinds):
            self.probes.append(tuple(kinds))
            return {k: {'ok': True, 'managed_instances': 0} for k in kinds}
        self.control = InfraControl(self.store, probe)
        self.p = self.control.create_provider('operator', {'name': 'Lab', 'adapter': 'local-sandbox-v1', 'config_ref': 'local-lab', 'runtime_kinds': ['container']}, 'register')
        self.t = self.control.create_template('operator', self.p['id'], catalog()['profiles'][0], 'template')

    def tearDown(self):
        self.tmp.cleanup()

    def action(self, action, key=None):
        p = self.control.get_provider('operator', self.p['id'])
        return self.control.provider_action('operator', p['id'], {'action': action, 'expected_revision': p['revision']}, key or action + str(p['revision']))

    def ready(self):
        self.action('verify')
        self.t = self.control.template_action('operator', self.t['id'], {'action': 'verify', 'expected_revision': 0}, 'verify-template')
        return self.action('enable')

    def submit(self, key='run'):
        return self.store.submit('operator', {'runtime_kind': 'container', 'timeout_seconds': 30, 'startup_delay_seconds': 0}, key)

    def test_enable_requires_real_verification_and_exact_ready_template(self):
        with self.assertRaises(Conflict):
            self.action('enable')
        self.action('verify')
        with self.assertRaises(Conflict):
            self.action('enable')
        self.control.template_action('operator', self.t['id'], {'action': 'verify', 'expected_revision': 0}, 'vt')
        p = self.action('enable')
        self.assertEqual(p['state'], 'ACTIVE')
        eid = self.submit()
        plan = json.loads(self.store.query('SELECT request_json FROM infra_executions WHERE id=?', (eid,))[0]['request_json'])['_plan']
        self.assertEqual((plan['registry_provider_id'], plan['registry_template_id']), (p['id'], self.t['id']))

    def test_replay_has_no_probe_and_rechecks_live_authorization(self):
        body = {'action': 'verify', 'expected_revision': 0}
        p = self.control.provider_action('operator', self.p['id'], body, 'same')
        self.assertEqual(self.control.provider_action('operator', self.p['id'], body, 'same'), p)
        self.assertEqual(len(self.probes), 1)
        with self.assertRaises(Conflict):
            self.control.provider_action('operator', self.p['id'], body | {'expected_revision': 1}, 'same')
        with self.store.tx() as con:
            con.execute('DELETE FROM owner_grants')
        with self.assertRaises(Denied):
            self.control.provider_action('operator', self.p['id'], body, 'same')

    def test_probe_failure_is_persisted_and_exception_body_is_private(self):
        def broken(kinds):
            raise RuntimeError('private endpoint and token')
        self.control.probe = broken
        p = self.action('verify')
        self.assertEqual(p['health'], 'UNHEALTHY')
        self.assertNotIn('private', json.dumps(p))
        with self.assertRaises(Conflict):
            self.action('enable')

    def test_probe_runs_outside_lock_and_stale_results_cannot_overwrite(self):
        def changes_during_probe(kinds):
            # This write would lock/fail if probing held a Store transaction.
            with self.store.tx() as con:
                con.execute("INSERT INTO infra_registry_control VALUES(?,1,NULL,NULL,'{}')", (self.p['id'],))
            return {k: {'ok': True, 'managed_instances': 0} for k in kinds}
        self.control.probe = changes_during_probe
        with self.assertRaises(Conflict):
            self.action('verify')
        self.assertEqual(self.control.get_provider('operator', self.p['id'])['health'], 'UNKNOWN')

    def test_expired_health_and_configuration_drift_fail_closed(self):
        self.ready()
        with self.store.tx() as con:
            con.execute('UPDATE infra_registry_control SET checked_at=? WHERE resource_id=?', (time.time()-301, self.p['id']))
        with self.assertRaises(PlanningError):
            self.submit()
        self.action('verify')
        with patch('provider.infra_control.configuration_hash', return_value='changed'):
            with self.assertRaises(PlanningError):
                self.submit()

    def test_drain_blocks_queued_and_new_work_without_legacy_fallback(self):
        old = self.submit('before-managed')
        self.ready()
        queued = self.submit('after-managed')
        self.action('drain')
        self.assertIsNone(self.store.admit())
        self.assertIsNone(self.store.admit())
        self.assertEqual(self.store.query('SELECT count(*) n FROM runtime_leases')[0]['n'], 0)
        for eid in [old, queued]:
            self.assertEqual(self.store.query('SELECT error FROM infra_executions WHERE id=?', (eid,))[0]['error'], 'INFRASTRUCTURE_UNAVAILABLE')
        with self.assertRaises(PlanningError):
            self.submit('draining')
        self.action('disable')
        with self.assertRaises(PlanningError):
            self.submit('disabled')
        self.assertEqual(len(self.store.query('SELECT * FROM infra_backend_bindings')), 1)

    def test_unreleased_leases_and_orphans_block_disable(self):
        self.ready()
        eid = self.submit()
        _, lease = self.store.admit()
        self.action('drain')
        with self.assertRaises(Conflict):
            self.action('disable')
        self.store.set_lease(lease['id'], 'CLEANUP_FAILED')
        with self.assertRaises(Conflict):
            self.action('disable')
        self.store.set_lease(lease['id'], 'RELEASED')
        self.store.transition(eid, 'SUCCEEDED')
        self.control.probe = lambda kinds: {k: {'ok': True, 'managed_instances': 1} for k in kinds}
        with self.assertRaises(Conflict):
            self.action('disable')
        self.control.probe = lambda kinds: {k: {'ok': True, 'managed_instances': 0} for k in kinds}
        self.assertEqual(self.action('disable')['state'], 'DISABLED')

    def test_retired_template_blocks_admission_without_changing_history(self):
        self.ready()
        eid = self.submit()
        self.control.template_action('operator', self.t['id'], {'action': 'retire', 'expected_revision': 1}, 'retire')
        self.assertIsNone(self.store.admit())
        with self.assertRaises(Conflict):
            self.control.template_action('operator', self.t['id'], {'action': 'verify', 'expected_revision': 2}, 'resurrect')
        self.assertEqual(self.store.query('SELECT state FROM infra_executions WHERE id=?', (eid,))[0]['state'], 'FAILED')

    def test_queued_legacy_plan_is_pinned_when_admitted_after_takeover(self):
        eid = self.submit()
        self.ready()
        execution, _ = self.store.admit()
        self.assertEqual(json.loads(execution['request_json'])['_plan']['registry_provider_id'], self.p['id'])

    def test_activation_race_with_legacy_admission_never_takes_over_live_lease(self):
        self.submit()
        self.action('verify')
        self.control.template_action('operator', self.t['id'], {'action': 'verify', 'expected_revision': 0}, 'vt')
        def enable():
            try:
                self.action('enable')
                return True
            except Conflict:
                return False
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            a = pool.submit(enable)
            b = pool.submit(self.store.admit)
            enabled, admitted = a.result(), b.result()
        if enabled:
            self.assertIn('registry_provider_id', json.loads(admitted[0]['request_json'])['_plan'])
        else:
            self.assertIsNotNone(admitted)
            self.assertEqual(self.store.query('SELECT * FROM infra_backend_bindings'), [])

    def test_schema10_migration_preserves_registered_resources_without_enabling_them(self):
        before_p = self.control.get_provider('operator', self.p['id'])
        with self.store.tx() as con:
            con.execute('DROP TABLE infra_backend_bindings')
            con.execute('DROP TABLE infra_registry_control')
            con.execute('DELETE FROM schema_version WHERE version=11')
        self.store.init()
        self.store.init()
        self.assertEqual(self.control.get_provider('operator', self.p['id']), before_p)
        self.assertEqual(self.store.query('SELECT * FROM infra_backend_bindings'), [])


if __name__ == '__main__':
    unittest.main(verbosity=2)
