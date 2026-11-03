import concurrent.futures
import copy
import json
import time
import unittest
from unittest.mock import patch

from provider.capabilities import Capabilities
from provider.agent_domain import Missing
from provider.db import Conflict
from provider.external_capabilities import ExternalCapabilities
from provider.harness_contract import CAPABILITIES, HARNESS, catalog
from provider.managed_contract import IMPLEMENTATIONS
from provider.managed_resources import ManagedResources
from provider.products import Denied
from provider.resource_ledger import ResourceLedger
from tests import test_harness_bindings as fixtures


class Adapter:
    implementation_sha256 = 'sha256:'+'e'*64
    def __init__(self, callback=None, result=None):
        self.calls = []
        self.callback = callback
        self.result = result or {'backend_instance_id':'fake-child'}

    def create(self, row):
        self.calls.append(row)
        if self.callback:
            self.callback()
        return self.result


class ManagedResourceTests(unittest.TestCase):
    tearDown = fixtures.HarnessBindingTests.tearDown
    infra_action = fixtures.HarnessBindingTests.infra_action
    selection = fixtures.HarnessBindingTests.selection
    publish = fixtures.HarnessBindingTests.publish
    running = fixtures.HarnessBindingTests.running
    submit = fixtures.HarnessBindingTests.submit

    def setUp(self):
        fixtures.HarnessBindingTests.setUp(self)
        self.template_id = 'template-'+'b'*32
        with self.store.tx() as con:
            con.execute("INSERT INTO owner_grants VALUES('alice','capability:browser')")
            con.execute("INSERT INTO infra_template_versions VALUES(?,?,'FakeBrowser','1','vm','browser',?,'fake-browser','none',1,256,'READY','operator',?)",
                        (self.template_id,self.provider['id'],'sha256:'+'d'*64,time.time()))
        self.definition = {'purpose':'browser','operations':['navigate','extract'],'adapter_sha256':'sha256:'+'e'*64}
        for context in [patch.dict(IMPLEMENTATIONS, {'browser-managed-v1':self.definition}),
                        patch.dict(CAPABILITIES, {'browser':CAPABILITIES['browser']|{'state':'implemented'}}),
                        patch.dict(HARNESS['byo-python-v2']['native_operations'], {'browser':['navigate','extract']})]:
            context.start()
            self.addCleanup(context.stop)
        self.adapter = Adapter()
        self.coordinator = ManagedResources(self.store, {('browser-managed-v1','vm'):self.adapter})

    def selected(self):
        result = self.selection()
        result['declaration']['capabilities'].append({'capability_id':'browser','implementation_id':'browser-managed-v1','operations':['navigate']})
        result['managed_templates'] = {'browser':self.template_id}
        return result

    def start(self):
        self.pub, self.execution, self.lease = self.running(self.selected())

    def acquire(self, seq=1, **extra):
        return self.coordinator.acquire(self.execution['id'],self.lease['id'],{'seq':seq,'capability_id':'browser'}|extra)

    def test_freeze_includes_exact_template_and_budget_without_mutating_selection(self):
        selected = self.selected()
        before = copy.deepcopy(selected)
        pub = self.publish(selected)
        self.assertEqual(before, selected)
        binding = json.loads(self.store.query('SELECT binding_json FROM publication_harness')[0]['binding_json'])['managed']
        self.assertEqual(binding['bindings']['browser']['template_id'],self.template_id)
        self.assertEqual(binding['bindings']['browser']['operations'],['navigate'])
        self.assertEqual(binding['budget']['max_children'],1)
        self.assertEqual(self.publish(selected),pub)

    def test_missing_template_extra_selection_wrong_purpose_and_unavailable_implementation_rejected(self):
        for templates in [{},{'browser':self.template['id']},{'browser':self.template_id,'code_execution':self.template_id}]:
            selected = self.selected()
            selected['managed_templates'] = templates
            with self.assertRaises((ValueError, Conflict)):
                self.publish(selected, 'bad')
        with patch.dict(IMPLEMENTATIONS, {}, clear=True):
            with self.assertRaises(ValueError):
                self.publish(self.selected(),'unavailable')

    def test_planned_capability_remains_unpublishable_without_production_adapter(self):
        with patch.dict(CAPABILITIES, {'browser':CAPABILITIES['browser']|{'state':'planned'}}):
            selected=self.selected()
            selected['declaration']['catalog_sha256']=catalog()['catalog_sha256']
            with self.assertRaises(ValueError):
                self.publish(selected)

    def test_explicit_permission_required_at_publish(self):
        with self.store.tx() as con:
            con.execute("DELETE FROM owner_grants WHERE permission='capability:browser'")
        with self.assertRaises(Denied):
            self.publish(self.selected())

    def test_allocate_once_outside_transaction_and_reuse_across_sequences(self):
        self.start()
        def writes_during_create():
            with self.store.tx() as con:
                self.assertEqual(con.execute('SELECT status FROM managed_resource_calls').fetchone()[0], 'PENDING')
        self.adapter.callback = writes_during_create
        first = self.acquire()
        self.assertTrue(first['ok'])
        self.assertEqual(first,self.acquire())
        self.assertEqual(self.acquire(2)['resource_id'],first['resource_id'])
        self.assertEqual(len(self.adapter.calls),1)
        self.assertEqual(self.adapter.calls[0]['template']['id'],self.template_id)
        self.assertNotIn('backend_instance_id',first)

    def test_concurrent_replays_only_create_once(self):
        self.start()
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results=list(pool.map(lambda _: self.acquire(),range(10)))
        self.assertEqual(len(self.adapter.calls),1)
        self.assertTrue(any(r['ok'] for r in results))
        self.assertEqual(len(self.store.query('SELECT * FROM capability_resource_leases')),1)

    def test_parent_forgery_legacy_execution_and_extra_identity_fields_rejected(self):
        self.start()
        with self.assertRaises(Missing):
            self.coordinator.acquire(self.execution['id'],'foreign',{'seq':1,'capability_id':'browser'})
        with self.assertRaises(ValueError):
            self.acquire(owner='bob')
        with self.assertRaises(ValueError):
            self.acquire(template_id=self.template_id)
        self.assertEqual(self.store.query('SELECT * FROM managed_resource_calls'),[])

    def test_adapter_is_exact_and_missing_adapter_allocates_nothing(self):
        self.start()
        self.coordinator.adapters={('browser-managed-v1','container'):self.adapter}
        with self.assertRaises(Conflict):
            self.acquire()
        self.assertEqual(self.store.query('SELECT * FROM execution_resource_budgets'),[])

    def test_wrong_adapter_version_allocates_nothing(self):
        self.start()
        self.adapter.implementation_sha256='sha256:'+'f'*64
        with self.assertRaises(Conflict):
            self.acquire()
        self.assertEqual(self.store.query('SELECT * FROM managed_resource_calls'),[])

    def test_process_interruption_leaves_pending_and_replay_never_recreates(self):
        self.start()
        def crash():
            raise SystemExit('simulated process interruption')
        self.adapter.callback=crash
        with self.assertRaises(SystemExit):
            self.acquire()
        self.assertEqual(self.store.query('SELECT status FROM managed_resource_calls')[0]['status'],'PENDING')
        replacement=Adapter()
        restarted=ManagedResources(self.store,{('browser-managed-v1','vm'):replacement})
        self.assertEqual(restarted.acquire(self.execution['id'],self.lease['id'],{'seq':1,'capability_id':'browser'})['error'],'RESULT_UNKNOWN')
        self.assertEqual(replacement.calls,[])

    def test_publish_rejects_aggregate_budget_before_execution(self):
        with patch('provider.planner.budget',return_value={'cpu':1,'memory_mb':3072}):
            with self.assertRaises(ValueError):
                self.publish(self.selected())

    def test_memory_and_mcp_share_contiguous_sequence_and_conflict_with_managed(self):
        self.start()
        self.acquire()
        memory=Capabilities(self.store)
        with self.assertRaises(Conflict):
            memory.call(self.execution['id'],self.lease['id'],{'seq':1,'op':'get','key':'k'})
        self.assertTrue(memory.call(self.execution['id'],self.lease['id'],{'seq':2,'op':'get','key':'k'})['ok'])
        with self.assertRaises(Conflict):
            self.acquire(2)
        external=ExternalCapabilities(self.store, backend=lambda request,check:{'tools':[]})
        self.assertTrue(external.call(self.execution['id'],self.lease['id'],{'seq':3,'op':'mcp.list'})['ok'])
        with self.assertRaises(Conflict):
            external.call(self.execution['id'],self.lease['id'],{'seq':1,'op':'mcp.list'})
        self.assertTrue(self.acquire(4)['ok'])

    def test_shared_limit_is_24_not_24_per_capability(self):
        self.start()
        self.assertTrue(Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':1,'op':'get','key':'k'})['ok'])
        for seq in range(2,25):
            self.assertTrue(self.acquire(seq)['ok'])
        with self.assertRaises(ValueError):
            self.acquire(25)
        self.assertEqual(len(self.adapter.calls),1)

    def test_revoke_blocks_cached_handle_and_creation(self):
        self.start()
        self.acquire()
        with self.store.tx() as con:
            con.execute("DELETE FROM owner_grants WHERE permission='capability:browser'")
        for seq in [1,2]:
            with self.assertRaises(Denied):
                self.acquire(seq)
        self.assertEqual(len(self.adapter.calls),1)

    def test_create_time_revocation_records_fact_but_returns_no_handle(self):
        self.start()
        def revoke():
            with self.store.tx() as con:
                con.execute("DELETE FROM owner_grants WHERE permission='capability:browser'")
        self.adapter.callback=revoke
        response=self.acquire()
        self.assertEqual(response['error'],'AUTHORIZATION_CHANGED')
        self.assertNotIn('resource_id',response)
        self.assertEqual(ResourceLedger(self.store).pending()[0]['state'],'READY')

    def test_create_time_cancel_returns_no_handle(self):
        self.start()
        self.adapter.callback=lambda:self.store.cancel(self.execution['id'])
        self.assertEqual(self.acquire()['error'],'AUTHORIZATION_CHANGED')
        self.assertEqual(ResourceLedger(self.store).pending()[0]['state'],'READY')

    def test_unknown_creation_never_retries_and_blocks_other_calls(self):
        self.start()
        def broken():
            raise TimeoutError('private-test-token')
        self.adapter.callback=broken
        self.assertEqual(self.acquire()['error'],'RESULT_UNKNOWN')
        self.assertEqual(self.acquire()['error'],'RESULT_UNKNOWN')
        with self.assertRaises(Conflict):
            self.acquire(2)
        with self.assertRaises(Conflict):
            Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':2,'op':'get','key':'k'})
        with self.assertRaises(Conflict):
            ExternalCapabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':2,'op':'mcp.list'})
        self.assertEqual(len(self.adapter.calls),1)
        self.assertNotIn('private-test-token',json.dumps(self.store.query('SELECT * FROM events')))
        self.assertEqual(self.store.capacity()['reserved']['active'],2)

    def test_invalid_create_receipt_is_unknown(self):
        self.start()
        self.adapter.result={'backend_instance_id':'invalid whitespace'}
        self.assertEqual(self.acquire()['error'],'RESULT_UNKNOWN')
        self.assertEqual(ResourceLedger(self.store).pending()[0]['state'],'UNKNOWN')

    def test_release_does_not_allow_same_execution_to_recreate_capability(self):
        self.start()
        resource=self.acquire()['resource_id']
        ledger=ResourceLedger(self.store)
        ledger.begin_release(resource)
        ledger.observe(resource,'absent',creation_settled=True)
        self.assertEqual(self.acquire()['error'],'RESOURCE_UNAVAILABLE')
        with self.assertRaises(Conflict):
            self.acquire(2)
        self.assertEqual(len(self.adapter.calls),1)

    def test_drain_allows_existing_handle_but_prevents_first_allocation(self):
        self.start()
        self.acquire()
        self.infra_action('drain')
        self.assertTrue(self.acquire()['ok'])
        self.assertTrue(self.acquire(2)['ok'])

    def test_template_or_implementation_drift_fails_before_cached_handle(self):
        self.start()
        self.acquire()
        with patch.dict(IMPLEMENTATIONS, {}, clear=True):
            with self.assertRaises(Conflict):
                self.acquire()
        with self.store.tx() as con:
            con.execute('UPDATE infra_template_versions SET image_digest=? WHERE id=?',('sha256:'+'f'*64,self.template_id))
        with self.assertRaises(Conflict):
            self.acquire()

    def test_schema14_migration_preserves_old_rows_and_adds_no_calls(self):
        with self.store.tx() as con:
            con.execute('DROP TABLE managed_resource_calls')
            con.execute('DELETE FROM schema_version WHERE version>=15')
            names=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            before={n:[tuple(r) for r in con.execute('SELECT * FROM '+n+' ORDER BY rowid')] for n in names}
        self.store.init();self.store.init()
        with self.store.tx() as con:
            after={n:[tuple(r) for r in con.execute('SELECT * FROM '+n+' ORDER BY rowid')] for n in names}
        self.assertEqual(before,after)
        self.assertEqual(self.store.query('SELECT * FROM managed_resource_calls'),[])
