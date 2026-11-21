"""PostgreSQL integration checks; only the caller's isolated test DB is allowed."""
import os
import unittest
import uuid

from agentone.vpc import VpcLedger
from provider.task_ledger import Ledger


@unittest.skipUnless(os.environ.get('LEDGER_DSN'), 'requires isolated PostgreSQL test database')
class VpcLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.db = Ledger(os.environ['LEDGER_DSN'])
        if not self.db.current_database().endswith('_test'):
            raise RuntimeError('VPC integration tests require a dedicated *_test database')
        self.vpcs = VpcLedger(self.db)
        self.vpcs.init()
        self.tenant = 'vpc-test-' + uuid.uuid4().hex

    def tearDown(self):
        with self.db._tx() as con:
            con.run('DELETE FROM vpc_node_status WHERE vpc_id IN (SELECT id FROM vpcs WHERE tenant=:t)', t=self.tenant)
            con.run('DELETE FROM vpcs WHERE tenant=:t', t=self.tenant)

    def test_release_reserves_vlan_and_cidr(self):
        first = self.vpcs.allocate(self.tenant, 'first')
        self.assertTrue(self.vpcs.release(self.tenant, first['id']))
        self.assertEqual(self.vpcs.get(self.tenant, first['id'])['state'], 'RELEASING')
        second = self.vpcs.allocate(self.tenant, 'second')
        self.assertNotEqual(first['vlan'], second['vlan'])
        self.assertNotEqual(first['cidr'], second['cidr'])
        self.assertTrue(self.vpcs.release(self.tenant, first['id']))

    def test_other_tenant_cannot_release(self):
        first = self.vpcs.allocate(self.tenant, 'first')
        self.assertFalse(self.vpcs.release(self.tenant + '-other', first['id']))
        self.assertEqual(self.vpcs.get(self.tenant, first['id'])['state'], 'ACTIVE')

    def test_release_requires_all_current_node_acknowledgements(self):
        first = self.vpcs.allocate(self.tenant, 'release')
        self.vpcs.release(self.tenant, first['id'])
        self.assertFalse(self.vpcs.finish_release(first['id'], 2, True))
        for node in ('ebn0001', 'ebn0002', 'ebn0003'):
            self.vpcs.record_node_status(first['id'], node, 2, 'ABSENT')
        self.assertFalse(self.vpcs.finish_release(first['id'], 2, True))
        self.assertFalse(self.vpcs.record_node_status(first['id'], 'hci0001', 1, 'ABSENT'))
        self.assertFalse(self.vpcs.finish_release(first['id'], 2, True))
        self.vpcs.record_node_status(first['id'], 'hci0001', 2, 'ABSENT')
        self.assertFalse(self.vpcs.finish_release(first['id'], 2, False))
        self.assertTrue(self.vpcs.finish_release(first['id'], 2, True))
        self.assertEqual(self.vpcs.get(self.tenant, first['id'])['state'], 'DELETED')

    def test_vm_addresses_are_stable_and_unique(self):
        first = self.vpcs.allocate(self.tenant, 'vmnet')
        a = self.vpcs.allocate_ip(self.tenant, first['id'], 'agent-a')
        self.assertEqual(a, self.vpcs.allocate_ip(self.tenant, first['id'], 'agent-a'))
        b = self.vpcs.allocate_ip(self.tenant, first['id'], 'agent-b')
        self.assertNotEqual(a, b)
        from agentone.vpc import vm_address_pool
        self.assertIn(a, vm_address_pool(first['cidr']))
        self.assertIn(b, vm_address_pool(first['cidr']))
        with self.db._tx() as con:
            con.run('DELETE FROM vpc_ips WHERE vpc_id=:i', i=first['id'])
