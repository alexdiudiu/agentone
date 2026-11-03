import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from provider.db import Conflict, Store
from provider.health_monitor import HealthMonitor
from provider.infra_configuration import catalog
from provider.infra_control import InfraControl
from provider.planner import PlanningError
from provider.worker import Worker


class HealthMonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.init()
        self.store.seed_users({'operator': {'role': 'user', 'token': 'o'*40, 'grants': ['platform:manage']}})
        self.good = lambda kinds: {k: {'ok': True, 'managed_instances': 0} for k in kinds}
        self.c = InfraControl(self.store, self.good)
        self.p = self.c.create_provider('operator', {'name': 'Lab', 'adapter': 'local-sandbox-v1', 'config_ref': 'local-lab', 'runtime_kinds': ['container']}, 'register')
        self.action('verify')
        template = self.c.create_template('operator', self.p['id'], catalog()['profiles'][0], 'template')
        self.c.template_action('operator', template['id'], {'action': 'verify', 'expected_revision': 0}, 'template-verify')
        self.action('enable')
        self.monitor = HealthMonitor(self.store, self.good)

    def tearDown(self):
        self.monitor.stop()
        self.tmp.cleanup()

    def action(self, action):
        p = self.c.get_provider('operator', self.p['id'])
        return self.c.provider_action('operator', p['id'], {'action': action, 'expected_revision': p['revision']}, action + str(p['revision']))

    def due(self):
        with self.store.tx() as con:
            con.execute('UPDATE infra_registry_control SET checked_at=? WHERE resource_id=?', (time.time()-301, self.p['id']))

    def test_healthy_refresh_extends_validity_without_changing_management_revision(self):
        before = self.c.get_provider('operator', self.p['id'])
        self.due()
        self.assertEqual(self.monitor.refresh_due(), 1)
        after = self.c.get_provider('operator', self.p['id'])
        self.assertEqual(after['revision'], before['revision'])
        self.assertGreater(after['checked_at'], time.time()-5)
        self.assertEqual(self.monitor.refresh_due(), 0)
        self.assertEqual(self.store.query('SELECT * FROM infra_health_events'), [])
        self.store.submit('operator', {'runtime_kind': 'container', 'timeout_seconds': 30}, 'fresh')

    def test_probe_failure_blocks_admission_and_recovery_does_not_enable_draining(self):
        self.due()
        self.monitor.probe = lambda kinds: {k: {'ok': False, 'error': 'PROBE_FAILED'} for k in kinds}
        self.assertEqual(self.monitor.refresh_due(), 1)
        with self.assertRaises(PlanningError):
            self.store.submit('operator', {'runtime_kind': 'container', 'timeout_seconds': 30}, 'failed')
        self.action('drain')
        self.due()
        self.monitor.probe = self.good
        self.monitor.refresh_due()
        provider = self.c.get_provider('operator', self.p['id'])
        self.assertEqual((provider['state'], provider['health']), ('DRAINING', 'HEALTHY'))
        self.assertEqual([(r['old_health'], r['new_health'], r['source']) for r in self.store.query('SELECT * FROM infra_health_events')],
                         [('HEALTHY', 'UNHEALTHY', 'worker-controller'), ('UNHEALTHY', 'HEALTHY', 'worker-controller')])

    def test_configuration_drift_is_never_silently_adopted(self):
        confirmed = self.store.query('SELECT config_sha256 FROM infra_registry_control WHERE resource_id=?', (self.p['id'],))[0]['config_sha256']
        with patch('provider.health_monitor.configuration_hash', return_value='new-config'):
            self.due()
            self.monitor.refresh_due()
            self.due()
            self.monitor.refresh_due()
        value = self.store.query('SELECT config_sha256 FROM infra_registry_control WHERE resource_id=?', (self.p['id'],))[0]['config_sha256']
        self.assertEqual(value, confirmed)
        self.assertEqual(self.c.get_provider('operator', self.p['id'])['health'], 'UNHEALTHY')

    def test_drain_during_probe_discards_old_sample(self):
        self.due()
        def probe(kinds):
            self.action('drain')
            return self.good(kinds)
        self.monitor.probe = probe
        self.assertEqual(self.monitor.refresh_due(), 0)
        self.assertEqual(self.c.get_provider('operator', self.p['id'])['state'], 'DRAINING')

    def test_human_probe_cannot_overwrite_newer_controller_sample(self):
        self.due()
        def probe(kinds):
            self.monitor.refresh_due()
            return {k: {'ok': False, 'error': 'OLDER_FAILURE'} for k in kinds}
        self.c.probe = probe
        with self.assertRaises(Conflict):
            self.action('verify')
        self.assertEqual(self.c.get_provider('operator', self.p['id'])['health'], 'HEALTHY')

    def test_disabled_provider_is_not_refreshed_or_reenabled(self):
        self.action('drain')
        self.action('disable')
        self.due()
        self.assertEqual(self.monitor.refresh_due(), 0)
        self.assertEqual(self.c.get_provider('operator', self.p['id'])['state'], 'DISABLED')

    def test_background_thread_refreshes_and_stops(self):
        called = threading.Event()
        self.due()
        def probe(kinds):
            called.set()
            return self.good(kinds)
        self.monitor.probe = probe
        self.monitor.start()
        self.assertTrue(called.wait(2))
        self.monitor.stop()
        self.assertFalse(self.monitor.thread.is_alive())

    def test_stop_during_probe_prevents_late_commit(self):
        started, release = threading.Event(), threading.Event()
        self.due()
        before = self.c.get_provider('operator', self.p['id'])
        def probe(kinds):
            started.set()
            release.wait(3)
            return self.good(kinds)
        self.monitor.probe = probe
        self.monitor.start()
        self.assertTrue(started.wait(2))
        self.monitor.stop()
        release.set()
        self.monitor.thread.join(2)
        self.assertFalse(self.monitor.thread.is_alive())
        self.assertEqual(self.c.get_provider('operator', self.p['id']), before)

    def test_worker_serve_owns_controller_lifecycle(self):
        worker = Worker(self.store, {})
        def tick():
            worker.stopping = True
        with patch('provider.health_monitor.HealthMonitor') as monitor, patch.object(worker, 'tick', side_effect=tick), patch('provider.worker.time.sleep'):
            worker.serve()
            monitor.return_value.start.assert_called_once()
            monitor.return_value.stop.assert_called_once()


if __name__ == '__main__':
    unittest.main(verbosity=2)
