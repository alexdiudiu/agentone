import json
import tempfile
import unittest
import xml.etree.ElementTree as ET

from provider.db import Store
from provider.vm import BASE_HASH, VM_MEMORY_MB
from provider.worker import Worker
from vm_broker.manager import Manager


class VMCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.manager = Manager(self.tmp.name)
        self.lease = {'id': 'lease-test', 'execution_id': 'execution-test'}

    def tearDown(self):
        self.tmp.cleanup()

    def test_small_domain_has_no_network_or_host_mount(self):
        _, folder = self.manager.location(self.lease)
        xml = ET.fromstring(self.manager.xml(self.lease, folder))
        self.assertEqual(xml.findtext('vcpu'), '1')
        self.assertEqual(int(xml.findtext('memory')), VM_MEMORY_MB)
        for kind in ('interface', 'filesystem', 'hostdev', 'graphics'):
            self.assertIsNone(xml.find('devices/' + kind))
        self.assertEqual(xml.find('devices/channel/target').get('name'), 'org.agentone.control')
        self.assertEqual(xml.find('os/loader').get('readonly'), 'yes')

    def test_directory_and_marker_boundaries(self):
        for value in ('../escape', '/etc', '', 'a' * 65):
            with self.assertRaises(ValueError):
                self.manager.location({**self.lease, 'id': value})
        _, folder = self.manager.location(self.lease)
        folder.mkdir()
        (folder / '.owner.json').write_text(json.dumps(self.lease))
        self.manager.check_marker(self.lease, folder)
        with self.assertRaises(ValueError):
            self.manager.check_marker({**self.lease, 'execution_id': 'foreign'}, folder)
        link = self.manager.instances / 'link'
        link.symlink_to('/tmp', target_is_directory=True)
        with self.assertRaises(ValueError):
            self.manager.location({**self.lease, 'id': 'link'})

    def test_vm_plan_and_failure_stays_on_vm(self):
        store = Store(self.tmp.name)
        store.init()
        store.seed_users({'a': {'token': 'x' * 40, 'role': 'user'}})
        store.submit('a', {'runtime_kind': 'vm', 'timeout_seconds': 30,
                          'startup_delay_seconds': 0}, 'vm-plan')
        row, lease = store.admit()
        actual = store.query('SELECT * FROM runtime_leases')[0]
        self.assertEqual((actual['provider'], actual['cpu'], actual['memory_mb']), ('vm', 1, 768))
        plan = json.loads(row['request_json'])['_plan']
        self.assertEqual(plan['disk_gib'], 4)
        self.assertIn(BASE_HASH, plan['image'])
        class Unavailable:
            def create(self, _):
                raise ConnectionError('controlled VM broker failure')
            def destroy(self, _):
                pass
        worker = Worker(store, {'vm': Unavailable()})
        with self.assertLogs('provider.worker', level='ERROR'):
            worker.run_one(row, lease)
        self.assertEqual(store.query('SELECT state FROM infra_executions')[0]['state'], 'FAILED')
        self.assertEqual(store.query('SELECT state FROM runtime_leases')[0]['state'], 'RELEASED')
