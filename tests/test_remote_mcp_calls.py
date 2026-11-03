import copy
import io
import json
import runpy
import unittest
from unittest.mock import Mock,patch
from pathlib import Path
from provider.capabilities import Capabilities
from provider.db import Conflict
from provider.dependencies import ProvisionAbort
from provider.external_capabilities import ExternalCapabilities
from provider.harness_contract import CAPABILITIES
from provider.mcp_remote_backend import RemoteConnection
from provider.mcp_remote_bindings import BACKENDS
from provider.mcp_remote_contract import CONNECTION_ID
from provider.mcp_remote_calls import RemoteMCPCalls
from provider.products import Denied
from provider import model_protocol_v2 as protocol
from tests import test_harness_bindings as fixtures

class Backend:
    implementation_sha256='sha256:'+'a'*64
    connection=RemoteConnection('https://mcp.example/mcp','private-test-token-abcdefghijkl')
    def __init__(self):self.calls=[];self.callback=None
    def __call__(self,request,check):
        self.calls.append(request);check()
        if self.callback:return self.callback()
        return {'tools':[{'name':'runtime_info'},{'name':'workspace_rules'}]} if request['op']=='mcp.list' else {'result':{'cpu':1}}

class RemoteCallsTests(unittest.TestCase):
    tearDown=fixtures.HarnessBindingTests.tearDown
    infra_action=fixtures.HarnessBindingTests.infra_action
    selection=fixtures.HarnessBindingTests.selection
    publish=fixtures.HarnessBindingTests.publish
    running=fixtures.HarnessBindingTests.running
    submit=fixtures.HarnessBindingTests.submit
    def setUp(self):
        fixtures.HarnessBindingTests.setUp(self)
        self.backend=Backend()
        for ctx in [patch.dict(CAPABILITIES,{'mcp_remote':CAPABILITIES['mcp_remote']|{'state':'implemented'}}),patch.dict(BACKENDS,{CONNECTION_ID:self.backend})]:ctx.start();self.addCleanup(ctx.stop)
        grants=[r['permission'] for r in self.store.query("SELECT permission FROM owner_grants WHERE owner='alice'")]
        self.store.seed_users({'alice':{'role':'user','token':'a'*40,'grants':grants+['capability:mcp_remote']}})
        self.remote=RemoteMCPCalls(self.store)
    def selected(self,ops=('runtime_info',)):
        value=self.selection()
        value['declaration']['capabilities'].append({'capability_id':'mcp_remote','implementation_id':'mcp-remote-v1','operations':list(ops)})
        return value
    def ready(self):self.pub,self.execution,self.lease=self.running(self.selected())
    def call(self,seq=1,tool='runtime_info',op='mcp_remote.call',**extra):
        request={'seq':seq,'op':op}
        if op.endswith('.call'):request.update(tool=tool,arguments={'kind':'vm'} if tool=='runtime_info' else {})
        return self.remote.call(self.execution['id'],self.lease['id'],request|extra)
    def test_binding_public_description_context_and_cache(self):
        self.ready();value=self.call();self.assertEqual(value,self.call());self.assertEqual(len(self.backend.calls),1)
        _,context,_=self.domain.prepare(self.execution)
        self.assertEqual(context['capabilities']['mcp_remote']['operations'],['runtime_info'])
        for text in [json.dumps(self.pub),json.dumps(context),json.dumps(self.store.query('SELECT * FROM events')),json.dumps(self.store.query('SELECT request_json FROM infra_executions'))]:
            self.assertNotIn('mcp.example',text);self.assertNotIn(self.backend.connection.token,text)
    def test_missing_permission_and_connection_or_endpoint_drift_fail_closed(self):
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE permission='capability:mcp_remote'")
        with self.assertRaises(Denied):self.publish(self.selected())
        with self.store.tx() as con:con.execute("INSERT INTO owner_grants VALUES('alice','capability:mcp_remote')")
        with patch.dict(BACKENDS,{},clear=True):
            with self.assertRaises(Conflict):self.publish(self.selected())
        self.ready();self.backend.connection=RemoteConnection('https://other.example/mcp','private-test-token-abcdefghijkl')
        with self.assertRaises(Conflict):self.call()
        self.assertFalse(self.backend.calls)
    def test_tool_filtering_shared_sequences_and_local_remote_quota(self):
        self.ready();self.assertEqual(self.call(op='mcp_remote.list')['tools'],[{'name':'runtime_info'}])
        self.assertEqual(self.call(2,tool='workspace_rules')['error'],'TOOL_NOT_ALLOWED')
        self.assertEqual(len(self.backend.calls),1)
        with self.assertRaises(Conflict):Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':1,'op':'get','key':'k'})
        self.assertTrue(Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':3,'op':'get','key':'k'})['ok'])
        local=ExternalCapabilities(self.store,lambda *args:{'result':{'cpu':1}})
        self.assertTrue(local.call(self.execution['id'],self.lease['id'],{'seq':4,'op':'mcp.call','tool':'runtime_info','arguments':{'kind':'vm'}})['ok'])
        for seq in range(5,10):self.assertTrue(self.call(seq)['ok'])
        self.assertEqual(self.call(10)['error'],'TOOL_CALL_QUOTA')
        self.assertEqual(local.call(self.execution['id'],self.lease['id'],{'seq':11,'op':'mcp.list'})['error'],'TOOL_CALL_QUOTA')
    def test_unknown_and_process_death_never_reissue_and_block_other_calls(self):
        self.ready()
        def crash():raise SystemExit('simulated process death')
        self.backend.callback=crash
        with self.assertRaises(SystemExit):self.call()
        self.assertEqual(self.call()['error'],'RESULT_UNKNOWN')
        with self.assertRaises(Conflict):self.call(2)
        with self.assertRaises(Conflict):Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':2,'op':'get','key':'k'})
        self.assertEqual(len(self.backend.calls),1)
    def test_timeout_is_durable_unknown_and_does_not_log_private_error(self):
        self.ready()
        def timeout():raise TimeoutError('private endpoint and token')
        self.backend.callback=timeout
        self.assertEqual(self.call()['error'],'RESULT_UNKNOWN');self.assertEqual(self.call()['error'],'RESULT_UNKNOWN')
        self.assertEqual(self.store.query('SELECT status FROM external_calls')[0]['status'],'PENDING')
        self.assertNotIn('private endpoint',json.dumps(self.store.query('SELECT * FROM events')))
    def test_conversation_revoke_hides_cache_and_result_when_revoked_during_call(self):
        self.ready()
        def revoked():
            ExternalCapabilities(self.store).revoke('alice',self.conv['revision_id'],'mcp_remote');return {'result':{'private':'result'}}
        self.backend.callback=revoked
        self.assertEqual(self.call()['error'],'AUTHORIZATION_CHANGED')
        with self.assertRaises(Denied):self.call()
        self.assertNotIn('private',self.store.query('SELECT response_json FROM external_calls')[0]['response_json'])
    def test_permission_revocation_hides_previous_success_and_bad_fields_do_not_dispatch(self):
        self.ready()
        for key in ['url','owner','connection_id','token','headers']:
            with self.assertRaises(ValueError):self.call(**{key:'forged'})
        self.call()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE permission='capability:mcp_remote'")
        with self.assertRaises(Denied):self.call()
        self.assertEqual(len(self.backend.calls),1)
    def test_interrupt_persisted_before_worker_notification(self):
        self.ready()
        def abort():raise ProvisionAbort('USER_CANCELED')
        self.backend.callback=abort
        with self.assertRaises(ProvisionAbort):self.call()
        self.assertEqual(self.store.query('SELECT status FROM external_calls')[0]['status'],'PENDING')

class RemoteGuestTests(unittest.TestCase):
    def test_sdk_remote_requests_do_not_add_identity_and_loop_maps_fixed_tools(self):
        calls=[];models=[]
        context={'capabilities':{'mcp_remote':{'operations':['runtime_info','workspace_rules']}},'harness':{'allowed_tools':['remote_runtime_info','remote_workspace_rules']},'history':[],'input':{'text':'Read rules'},'snapshot':{'system':''}}
        def call(op,key=None,value=None,**kwargs):
            calls.append((op,key))
            if op=='model.call':
                models.append(copy.deepcopy(kwargs));protocol.validate({'seq':len(calls),'op':op,**kwargs})
                if len(models)==1:return {'ok':True,'content':[{'type':'tool_use','id':'remote','name':'remote_runtime_info','input':{'kind':'vm'}}],'stop_reason':'tool_use'}
                return {'ok':True,'content':[{'type':'text','text':'Complete'}],'stop_reason':'end_turn'}
            self.assertEqual((op,key,value),('mcp_remote.call','runtime_info',{'kind':'vm'}));return {'ok':True,'result':{'cpu':1}}
        def runtime(path):return {'call':call} if path.endswith('capability_client.py') else vars(protocol)
        out=io.StringIO()
        with patch('runpy.run_path',side_effect=runtime),patch('sys.stdin',io.StringIO(json.dumps(context))),patch('sys.stdout',out):exec(compile(Path('examples/standard_loop/agent.py').read_text(),'<loop>','exec'),{})
        self.assertIn(('mcp_remote.call','runtime_info'),calls)
        self.assertEqual([t['name'] for t in models[0]['tools']],['remote_runtime_info','remote_workspace_rules'])
        self.assertEqual(json.loads(out.getvalue())['result']['tool_events'][0]['status'],'OK')
