import base64
import copy
import json
from pathlib import Path
import runpy
import tempfile
import time
import unittest
from unittest.mock import Mock,patch

from provider.capabilities import Capabilities
from provider.capability_mailbox import Mailbox
from provider.db import Conflict
from provider.external_capabilities import ExternalCapabilities
from provider.harness_contract import CAPABILITIES,compile_manifest
from provider.long_memory import LongMemory
from provider.long_memory_calls import LongMemoryCalls
from provider.products import Denied
from tests import test_harness_bindings as fixtures


class LongMemoryCallsTests(unittest.TestCase):
    tearDown=fixtures.HarnessBindingTests.tearDown
    selection=fixtures.HarnessBindingTests.selection
    infra_action=fixtures.HarnessBindingTests.infra_action
    submit=fixtures.HarnessBindingTests.submit
    publish=fixtures.HarnessBindingTests.publish
    running=fixtures.HarnessBindingTests.running
    def setUp(self):
        fixtures.HarnessBindingTests.setUp(self)
        grants=[r['permission'] for r in self.store.query("SELECT permission FROM owner_grants WHERE owner='alice'")]
        self.store.seed_users({'alice':{'role':'user','token':'alice'*40,'grants':grants+['memory:read','memory:write']}})
        self.memory=LongMemory(self.store);self.namespace=self.memory.create('alice',self.product['id'],'explicit')
        p=patch.dict(CAPABILITIES,{'memory_longterm':CAPABILITIES['memory_longterm']|{'state':'implemented'}});p.start();self.addCleanup(p.stop)
        self.calls=LongMemoryCalls(self.store)
    def selected(self,ops=('get','put','delete'),**kwargs):
        s=self.selection(**kwargs);s['declaration']['capabilities'].append({'capability_id':'memory_longterm','implementation_id':'memory-user-agent-v1','operations':list(ops)});return s
    def ready(self,ops=('get','put','delete')):self.pub,self.execution,self.lease=self.running(self.selected(ops))
    def call(self,seq=1,op='get',key='fact',**fields):
        return self.calls.call(self.execution['id'],self.lease['id'],{'seq':seq,'op':'long_memory.'+op,'key':key}|fields)
    def put(self,seq=1,rev=0,value='private-fact'):
        return self.call(seq,'put',value=value,expected_revision=rev)
    def test_fixed_scope_guest_description_and_real_host_provenance(self):
        self.ready();self.assertTrue(self.put()['ok']);self.assertTrue(self.call(2)['record']['found'])
        record=self.memory.get('alice',self.product['id'],'fact')
        self.assertEqual((record['writer_kind'],record['writer_id'],record['source_execution_id'],record['source_conversation_id']),('execution',self.execution['id'],self.execution['id'],self.conv['id']))
        _,context,_=self.domain.prepare(self.execution)
        self.assertEqual(context['capabilities']['memory_longterm']['operations'],['delete','get','put'])
        self.assertNotIn(self.namespace['id'],json.dumps(context));self.assertNotIn('private-fact',json.dumps(context))
        for table in ('external_calls','long_memory_receipts','long_memory_audit','events'):
            self.assertNotIn('private-fact',json.dumps(self.store.query('SELECT * FROM '+table)))
    def test_new_conversation_reads_same_agent_after_failed_turn_but_session_memory_is_separate(self):
        self.ready();original=self.conv;self.put()
        self.store.transition(self.execution['id'],'FAILED','fixed-test-failure');self.store.set_lease(self.lease['id'],'RELEASED')
        self.conv=self.domain.create('alice',self.pub['id'],'second');turn=self.submit('second')
        self.execution,self.lease=self.store.admit();self.store.set_lease(self.lease['id'],'READY');self.store.transition(self.execution['id'],'RUNNING')
        self.assertEqual(self.call()['record']['value'],'private-fact')
        self.assertNotEqual(original['memory_id'],self.conv['memory_id'])
        self.assertFalse(Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':2,'op':'get','key':'fact'})['found'])
    def test_deleted_read_receipt_does_not_recover_private_value_and_old_write_does_not_resurrect(self):
        self.ready();first=self.put();old=self.call(2)
        self.assertEqual(old,self.call(2))
        self.memory.delete('alice',self.product['id'],'fact',1,'owner-delete')
        self.assertEqual(self.call(2),{'seq':2,'ok':False,'error':'MEMORY_CHANGED'})
        self.assertEqual(self.put(),first)
        self.assertEqual(self.memory.get('alice',self.product['id'],'fact')['state'],'DELETED')
        self.assertNotIn('private-fact',json.dumps(self.store.query('SELECT response_json FROM external_calls')))
    def test_current_grants_and_conversation_revocation_apply_before_replay(self):
        self.ready();self.put();self.call(2)
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='memory:read'")
        with self.assertRaises(Denied):self.call(2)
        with self.store.tx() as con:
            con.execute("INSERT INTO owner_grants VALUES('alice','memory:read')")
            con.execute("UPDATE external_bindings SET state='REVOKED' WHERE kind='memory_longterm'")
        with self.assertRaises(Conflict):self.call(2)
    def test_operation_restriction_and_explicit_conflict_advance_shared_sequence(self):
        self.ready(('get',))
        self.assertEqual(self.put()['error'],'OPERATION_NOT_ALLOWED')
        self.assertFalse(self.call(2)['record']['found'])
        with self.assertRaises(Conflict):Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':2,'op':'get','key':'fact'})
        self.assertTrue(Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':3,'op':'get','key':'fact'})['ok'])
    def test_cas_conflict_is_definite_and_does_not_mutate(self):
        self.ready();self.put()
        self.assertEqual(self.put(2)['error'],'MEMORY_REVISION_CONFLICT')
        self.assertEqual(self.call(3)['record']['revision'],1)
        self.assertEqual(len(self.store.query('SELECT * FROM long_memory_audit')),1)
    def test_unknown_other_capability_blocks_memory_without_dispatch(self):
        self.ready()
        remote=ExternalCapabilities(self.store,lambda *args:(_ for _ in ()).throw(SystemExit('simulated helper interruption')))
        with self.assertRaises(SystemExit):remote.call(self.execution['id'],self.lease['id'],{'seq':1,'op':'mcp.call','tool':'runtime_info','arguments':{'kind':'vm'}})
        with self.assertRaises(Conflict):self.put(2)
        self.assertEqual(self.store.query('SELECT * FROM long_memory_records'),[])
    def test_legacy_timeout_is_also_unresolved_for_later_long_memory_writes(self):
        self.ready()
        external=ExternalCapabilities(self.store,lambda *args:(_ for _ in ()).throw(TimeoutError()))
        result=external.call(self.execution['id'],self.lease['id'],{'seq':1,'op':'mcp.call','tool':'runtime_info','arguments':{'kind':'vm'}})
        self.assertEqual(result['error'],'DOWNSTREAM_TIMEOUT')
        with self.assertRaises(Conflict):self.put(2)
        self.assertEqual(self.store.query('SELECT * FROM long_memory_records'),[])
    def test_other_agent_freezes_its_own_scope_and_foreign_owner_cannot_publish(self):
        other=self.domain.register('alice',self.registration,'other-agent')
        ns=self.memory.create('alice',other['id'],'other-scope')
        selected=self.selected()
        pub=self.domain.publish('alice',other['id'],self.policy,'','other-release',harness=selected)
        self.assertEqual(pub['harness']['memory_longterm']['namespace_id'],ns['id'])
        self.assertNotEqual(ns['id'],self.namespace['id'])
        with self.assertRaises(Exception):self.domain.publish('bob',self.product['id'],self.policy,'','foreign',harness=selected)
    def test_closed_conversation_cleanup_preserves_long_memory(self):
        from provider.lifecycle import Lifecycle
        self.ready();self.put();self.store.transition(self.execution['id'],'FAILED','test-failure');self.store.set_lease(self.lease['id'],'RELEASED')
        version=self.domain.get('alice',self.conv['id'])['version']
        lifecycle=Lifecycle(self.store);lifecycle.close('alice',self.conv['id'],version,'close')
        lifecycle.cleanup('alice',self.conv['id'],'cleanup')
        self.assertEqual(self.memory.get('alice',self.product['id'],'fact')['value'],'private-fact')
    def test_cancel_and_expiry_prevent_cached_and_new_calls(self):
        self.ready();self.put()
        with self.store.tx() as con:con.execute('UPDATE runtime_leases SET expires_at=0 WHERE id=?',(self.lease['id'],))
        with self.assertRaises(Conflict):self.put()
        with self.store.tx() as con:con.execute('UPDATE runtime_leases SET expires_at=? WHERE id=?',(time.time()+60,self.lease['id']))
        self.store.cancel(self.execution['id'])
        with self.assertRaises(Conflict):self.call(2)
        self.assertEqual(self.memory.get('alice',self.product['id'],'fact')['value'],'private-fact')
    def test_identity_fields_and_changed_request_are_rejected(self):
        self.ready()
        for field in ('owner','namespace_id','source_execution_id','source_conversation_id','writer_id','idem_key'):
            with self.assertRaises(ValueError):self.call(**{field:'forged'})
        self.put()
        with self.assertRaises(Conflict):self.put(value='changed')
        with self.assertRaises(ValueError):self.put(2,rev=True)
    def test_no_namespace_or_standard_or_planned_capability_cannot_publish(self):
        with patch.dict(CAPABILITIES,{'memory_longterm':CAPABILITIES['memory_longterm']|{'state':'planned'}}):
            with self.assertRaises(ValueError):self.publish(self.selected())
        standard=compile_manifest(self.selected(standard=True,model=True)['declaration'])
        self.assertTrue({'long_memory_get','long_memory_put','long_memory_delete'}<={t['name'] for t in standard['model_tools']})
        with self.store.tx() as con:con.execute('DELETE FROM long_memory_namespaces')
        with self.assertRaises(Conflict):self.publish(self.selected())
    def test_unselected_legacy_and_cross_agent_namespace_cannot_be_injected(self):
        self.pub,self.execution,self.lease=self.running(self.selection())
        with self.assertRaises(Conflict):self.call()
        self.assertFalse(self.store.query("SELECT * FROM external_calls WHERE kind='memory_longterm'"))
    def test_pinned_binding_tampering_is_not_accepted(self):
        self.ready()
        with self.store.tx() as con:
            row=con.execute('SELECT request_json FROM infra_executions WHERE id=?',(self.execution['id'],)).fetchone();request=json.loads(row[0])
            request['_agent']['memory_longterm_binding']['namespace_id']='longmem-foreign'
            con.execute('UPDATE infra_executions SET request_json=? WHERE id=?',(json.dumps(request),self.execution['id']))
        with self.assertRaises(Conflict):self.call()
    def test_binding_preview_resolves_only_an_owned_prepared_agent(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from provider.harness_api import make_router
        app=FastAPI();app.include_router(make_router(self.store,lambda:{'id':'alice'}))
        selected=self.selected()
        with TestClient(app) as client:
            self.assertEqual(client.post('/agentone/v3/harness/preview-binding',json=selected).status_code,422)
            valid=client.post('/agentone/v3/harness/preview-binding',json=selected|{'agent_id':self.product['id']})
            self.assertEqual(valid.status_code,200,valid.text)
            self.assertEqual(valid.json()['memory_longterm']['namespace_id'],self.namespace['id'])
            foreign=self.domain.register('bob',self.registration,'foreign')
            self.assertEqual(client.post('/agentone/v3/harness/preview-binding',json=selected|{'agent_id':foreign['id']}).status_code,404)
    def test_mailbox_and_sdk_request_fields(self):
        self.ready();instance=Mock();mailbox=Mailbox(self.store,self.execution,self.lease,instance)
        request={'seq':1,'op':'long_memory.put','key':'fact','value':42,'expected_revision':0}
        def execute(command):
            if command[-1]==mailbox.read:return Mock(exit_code=0,output=base64.b64encode(json.dumps(request).encode()))
            self.assertTrue(json.loads(base64.b64decode(command[-1]))['ok']);return Mock(exit_code=0,output=b'')
        instance.exec_run.side_effect=execute;mailbox.poll()
        self.assertEqual(self.memory.get('alice',self.product['id'],'fact')['value'],42)
        sdk=runpy.run_path('provider/capability_client_v2.py');call=sdk['call']
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);call.__globals__['_root']=root
            for seq,op in enumerate(('long_memory.get','long_memory.put','long_memory.delete'),1):
                (root/'capability-response.json').write_text(json.dumps({'seq':seq,'ok':True}))
                kwargs={'expected_revision':4} if op!='long_memory.get' else {}
                self.assertTrue(call(op,'fact',42,**kwargs)['ok'])
                payload=json.loads((root/'capability-request.json').read_text())
                self.assertEqual(payload['seq'],seq);self.assertNotIn('namespace_id',payload)
                self.assertEqual(set(payload),{'seq','op','key'}|({'value','expected_revision'} if op.endswith('put') else {'expected_revision'} if op.endswith('delete') else set()))
