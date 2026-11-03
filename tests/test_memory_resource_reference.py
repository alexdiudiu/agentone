import unittest
from provider.db import Conflict
from tests import test_long_memory_calls as fixtures

class MemoryResourceReference(unittest.TestCase):
    setUp=fixtures.LongMemoryCallsTests.setUp
    tearDown=fixtures.LongMemoryCallsTests.tearDown
    selection=fixtures.LongMemoryCallsTests.selection
    infra_action=fixtures.LongMemoryCallsTests.infra_action
    selected=fixtures.LongMemoryCallsTests.selected
    def test_explicit_namespace_reference_is_fixed_to_current_owner_and_agent(self):
        selected=self.selected();selected['memory_namespace_id']=self.namespace['id']
        pub=self.domain.publish('alice',self.product['id'],self.policy,'','correct',harness=selected)
        self.assertEqual(pub['harness']['memory_longterm']['namespace_id'],self.namespace['id'])
        other=self.domain.register('alice',self.registration|{'name':'Other Agent'},'other')
        ns=self.memory.create('alice',other['id'],'other-namespace')
        selected['memory_namespace_id']=ns['id']
        with self.assertRaises(Conflict):self.domain.publish('alice',self.product['id'],self.policy,'','wrong',harness=selected)
        self.assertEqual(len(self.store.query('SELECT * FROM long_memory_namespaces')),2)
    def test_namespace_id_does_not_enable_undeclared_memory(self):
        selected=self.selection();selected['memory_namespace_id']=self.namespace['id']
        with self.assertRaises(Conflict):self.domain.publish('alice',self.product['id'],self.policy,'','undeclared',harness=selected)
