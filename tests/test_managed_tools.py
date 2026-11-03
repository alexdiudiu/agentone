import base64
import json
import unittest
from unittest.mock import Mock

from provider.capabilities import Capabilities
from provider.capability_mailbox import Mailbox
from provider.db import Conflict
from provider.dependencies import ProvisionAbort
from provider.external_capabilities import ExternalCapabilities
from provider.lifecycle import Lifecycle
from provider.managed_tools import ManagedTools
from provider.products import Denied
from provider.resource_ledger import ResourceLedger
from tests import test_managed_resources as fixtures


class ManagedToolsTests(unittest.TestCase):
    tearDown=fixtures.ManagedResourceTests.tearDown
    infra_action=fixtures.ManagedResourceTests.infra_action
    selection=fixtures.ManagedResourceTests.selection
    publish=fixtures.ManagedResourceTests.publish
    running=fixtures.ManagedResourceTests.running
    submit=fixtures.ManagedResourceTests.submit
    start=fixtures.ManagedResourceTests.start
    acquire=fixtures.ManagedResourceTests.acquire

    def setUp(self):
        fixtures.ManagedResourceTests.setUp(self)
        self.browser_ops=['navigate','extract']
        self.adapter.command=Mock(return_value={'text':'private-page-body','title':'candidate'})
        self.tools=ManagedTools(self.store,self.coordinator.adapters)

    def selected(self):
        value=fixtures.ManagedResourceTests.selected(self)
        value['declaration']['capabilities'][-1]['operations']=self.browser_ops
        return value

    def ready(self):
        self.start();self.acquire()

    def call(self,seq=2,op='browser.extract',**extra):
        return self.tools.call(self.execution['id'],self.lease['id'],{'seq':seq,'op':op}|extra)

    def test_tool_replay_calls_adapter_once_and_does_not_log_private_content(self):
        self.ready()
        first=self.call()
        self.assertEqual(first,self.call())
        self.assertEqual(first['result']['text'],'private-page-body')
        self.assertEqual(self.adapter.command.call_count,1)
        self.assertNotIn('private-page-body',json.dumps(self.store.query('SELECT * FROM events')))

    def test_navigation_and_extract_are_separately_authorized(self):
        self.browser_ops=['navigate'];self.ready()
        with self.assertRaises(Denied):self.call()
        self.assertTrue(self.call(op='browser.navigate',target='validation-catalog')['ok'])

    def test_arbitrary_target_resource_id_script_and_identity_rejected(self):
        self.ready()
        for request in [{'target':'https://example.com'},{'target':'file:///etc/passwd'},{'target':'validation-catalog','resource_id':'foreign'}]:
            with self.assertRaises(ValueError):self.call(op='browser.navigate',**request)
        with self.assertRaises(ValueError):self.call(script='return 1')
        with self.assertRaises(ValueError):self.call(owner='bob')
        self.adapter.command.assert_not_called()

    def test_revocation_blocks_cached_result(self):
        self.ready();self.call()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE permission='capability:browser'")
        with self.assertRaises(Denied):self.call()
        self.assertEqual(self.adapter.command.call_count,1)

    def test_public_target_does_not_silently_reuse_offline_token(self):
        self.ready();self.adapter.navigation_target='validation-public-example'
        with self.assertRaises(ValueError):self.call(op='browser.navigate',target='validation-catalog')
        self.assertTrue(self.call(op='browser.navigate',target='validation-public-example')['ok'])
        with self.assertRaises(ValueError):self.call(op='browser.navigate',target='validation-catalog')
        self.assertEqual(self.adapter.command.call_count,1)

    def test_offline_implementation_rejects_public_target_before_intent(self):
        self.ready()
        with self.assertRaises(ValueError):self.call(op='browser.navigate',target='validation-public-example')
        self.assertFalse(self.store.query('SELECT * FROM managed_tool_calls'))
        self.adapter.command.assert_not_called()

    def test_cancellation_during_tool_returns_no_page_content(self):
        self.ready()
        def cancel(*args):
            self.store.cancel(self.execution['id']);return {'text':'private-page-body'}
        self.adapter.command.side_effect=cancel
        response=self.call()
        self.assertEqual(response['error'],'AUTHORIZATION_CHANGED')
        self.assertNotIn('private-page-body',json.dumps(response))

    def test_unknown_tool_result_never_reissued_and_blocks_new_sequences(self):
        self.ready();self.adapter.command.side_effect=TimeoutError('private endpoint')
        self.assertEqual(self.call()['error'],'RESULT_UNKNOWN')
        self.assertEqual(self.call()['error'],'RESULT_UNKNOWN')
        for action in [lambda:self.call(3),lambda:self.acquire(3),lambda:Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':3,'op':'get','key':'k'}),lambda:ExternalCapabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':3,'op':'mcp.list'})]:
            with self.assertRaises(Conflict):action()
        self.assertEqual(self.adapter.command.call_count,1)

    def test_interrupt_is_durable_before_propagating_to_worker(self):
        self.ready()
        count=0
        def check():
            nonlocal count
            count+=1
            if count==3:raise ProvisionAbort('USER_CANCELED')
        with self.assertRaises(ProvisionAbort):
            self.tools.call(self.execution['id'],self.lease['id'],{'seq':2,'op':'browser.extract'},check)
        self.assertEqual(self.store.query('SELECT status FROM managed_tool_calls')[0]['status'],'UNKNOWN')

    def test_process_interruption_keeps_pending_and_replay_does_not_execute(self):
        self.ready();self.adapter.command.side_effect=SystemExit('simulated interruption')
        with self.assertRaises(SystemExit):self.call()
        self.adapter.command.side_effect=None
        restarted=ManagedTools(self.store,self.coordinator.adapters)
        self.assertEqual(restarted.call(self.execution['id'],self.lease['id'],{'seq':2,'op':'browser.extract'})['error'],'RESULT_UNKNOWN')
        self.assertEqual(self.adapter.command.call_count,1)

    def test_all_four_call_tables_share_sequence_and_limit(self):
        self.ready();self.call()
        with self.assertRaises(Conflict):Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':2,'op':'get','key':'k'})
        with self.assertRaises(Conflict):ExternalCapabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':2,'op':'mcp.list'})
        with self.assertRaises(Conflict):self.acquire(2)
        self.assertTrue(Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':3,'op':'get','key':'k'})['ok'])
        for seq in range(4,25):self.assertTrue(self.call(seq)['ok'])
        with self.assertRaises(ValueError):self.call(25)

    def test_mailbox_dispatches_acquire_and_tools_using_host_execution_identity(self):
        self.start()
        instance=Mock()
        mailbox=Mailbox(self.store,self.execution,self.lease,instance,managed_adapters=self.coordinator.adapters)
        for request in [{'seq':1,'op':'browser.acquire'},{'seq':2,'op':'browser.navigate','target':'validation-catalog'},{'seq':3,'op':'browser.extract'}]:
            def execute(command):
                if command[-1]==mailbox.read:
                    return Mock(exit_code=0,output=base64.b64encode(json.dumps(request).encode()))
                self.assertTrue(json.loads(base64.b64decode(command[-1]))['ok'])
                return Mock(exit_code=0,output=b'')
            instance.exec_run.side_effect=execute
            mailbox.poll()
        self.assertEqual(len(self.adapter.calls),1)
        self.assertEqual(self.adapter.command.call_count,2)

    def test_context_describes_browser_and_copyable_sdk(self):
        self.start()
        _,context,_=self.domain.prepare(self.execution)
        self.assertEqual(context['capabilities']['browser']['operations'],['extract','navigate'])
        self.assertEqual(context['capabilities']['browser']['client_path'],'/workspace/capability_client.py')

    def test_conversation_cleanup_redacts_browser_receipts(self):
        self.ready();self.call()
        resource=ResourceLedger(self.store).pending()[0]
        ResourceLedger(self.store).begin_release(resource['id'])
        ResourceLedger(self.store).observe(resource['id'],'absent',creation_settled=True)
        self.store.transition(self.execution['id'],'FAILED')
        self.store.set_lease(self.lease['id'],'RELEASED')
        life=Lifecycle(self.store)
        current=self.domain.get('alice',self.conv['id'])
        life.close('alice',self.conv['id'],current['version'],'close')
        self.assertEqual(life.cleanup('alice',self.conv['id'],'cleanup')['state'],'DONE')
        self.assertEqual(self.store.query('SELECT response_json FROM managed_tool_calls')[0]['response_json'],'{}')

    def test_schema15_upgrade_preserves_old_rows_and_adds_no_tool_calls(self):
        with self.store.tx() as con:
            con.execute('DROP TABLE managed_tool_calls');con.execute('DELETE FROM schema_version WHERE version>=16')
            names=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            before={n:[tuple(r) for r in con.execute('SELECT * FROM '+n+' ORDER BY rowid')] for n in names}
        self.store.init();self.store.init()
        with self.store.tx() as con:after={n:[tuple(r) for r in con.execute('SELECT * FROM '+n+' ORDER BY rowid')] for n in names}
        self.assertEqual(before,after)
        self.assertEqual(self.store.query('SELECT * FROM managed_tool_calls'),[])
