import unittest
from unittest.mock import patch
from provider.capability_services import CapabilityServices,require_enabled
from provider.harness_contract import CAPABILITIES
from provider.db import Conflict
from provider.products import Denied
from tests import test_long_memory_calls as fixtures


class Services(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.LongMemoryCallsTests();self.f.setUp();self.addCleanup(self.f.tearDown);self.addCleanup(self.f.doCleanups)
        self.service=CapabilityServices(self.f.store)
    def action(self,action,revision=0,key=None):
        return self.service.action('operator','memory_longterm',{'action':action,'expected_revision':revision},key or action+str(revision))
    def test_platform_permission_does_not_grant_owner_content_and_unconfigured_cannot_enable(self):
        with self.assertRaises(Denied):self.service.listing('alice')
        with self.assertRaises(Conflict):self.service.action('operator','browser',{'action':'enable','expected_revision':0},'enable')
        self.assertEqual(len(self.service.listing('operator')),6)
    def test_disable_blocks_new_and_cached_guest_calls_but_keeps_value(self):
        self.f.ready();self.f.put();self.f.call(2)
        result=self.action('disable');self.assertEqual(self.action('disable'),result)
        with self.assertRaises(Conflict):self.f.call(2)
        self.assertEqual(self.f.memory.get('alice',self.f.product['id'],'fact')['value'],'private-fact')
        with self.assertRaises(Conflict):self.action('enable',1)
        with patch.object(self.service,'verify'):
            verified=self.action('verify',1);self.assertEqual(verified['health'],'HEALTHY')
        self.action('enable',2)
        self.assertEqual(self.f.call(2)['record']['value'],'private-fact')
    def test_failed_verification_stays_unhealthy_and_stale_revision_rejected(self):
        with patch.object(self.service,'verify',side_effect=RuntimeError('private endpoint token')):result=self.action('verify')
        self.assertEqual(result['health'],'UNHEALTHY');self.assertNotIn('private endpoint',str(result))
        with self.f.store.tx() as con:
            with self.assertRaises(Conflict):require_enabled(con,'memory_longterm')
        with self.assertRaises(Conflict):self.action('disable',0,'stale')
