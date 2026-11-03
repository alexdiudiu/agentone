import base64
import copy
import io
import json
import runpy
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock,patch

from provider.capabilities import Capabilities
from provider.capability_mailbox import Mailbox
from provider.db import Conflict
from provider.dependencies import ProvisionAbort
from provider.external_capabilities import ExternalCapabilities
from provider.harness_contract import CAPABILITIES,catalog,compile_manifest
from provider.managed_contract import IMPLEMENTATIONS
from provider.managed_resources import ManagedResources
from provider.managed_tools import ManagedTools
from provider import model_protocol_v2 as protocol
from provider.products import Denied
from tests import test_harness_bindings as fixtures
from tests.test_managed_resources import Adapter


class CodeTools(unittest.TestCase):
    tearDown=fixtures.HarnessBindingTests.tearDown
    infra_action=fixtures.HarnessBindingTests.infra_action
    selection=fixtures.HarnessBindingTests.selection
    publish=fixtures.HarnessBindingTests.publish
    running=fixtures.HarnessBindingTests.running
    submit=fixtures.HarnessBindingTests.submit

    def setUp(self):
        fixtures.HarnessBindingTests.setUp(self)
        self.code_template='template-'+'c'*32
        with self.store.tx() as con:
            con.execute("INSERT INTO owner_grants VALUES('alice','capability:code')")
            con.execute("INSERT INTO infra_template_versions VALUES(?,?,'FakeCode','1','vm','code',?,'fake-code','none',1,512,'READY','operator',?)",(self.code_template,self.provider['id'],'sha256:'+'d'*64,time.time()))
        self.definition={'purpose':'code','operations':['execute'],'adapter_sha256':'sha256:'+'e'*64,'profile_ref':'fake-code'}
        for ctx in [patch.dict(IMPLEMENTATIONS,{'code-managed-v1':self.definition}),patch.dict(CAPABILITIES,{'code_execution':CAPABILITIES['code_execution']|{'state':'implemented'}})]:
            ctx.start();self.addCleanup(ctx.stop)
        self.adapter=Adapter()
        self.adapter.execute=Mock(return_value={'status':'completed','exit_code':0,'text':'42\n','truncated':False})
        self.adapters={('code-managed-v1','vm'):self.adapter}
        self.resources=ManagedResources(self.store,self.adapters);self.tools=ManagedTools(self.store,self.adapters)

    def selected(self,standard=False):
        value=self.selection(standard=standard,model=standard,workspace=('write_file',))
        value['declaration']['capabilities'].append({'capability_id':'code_execution','implementation_id':'code-managed-v1','operations':['execute']})
        value['managed_templates']={'code_execution':self.code_template};return value

    def ready(self):
        self.pub,self.execution,self.lease=self.running(self.selected())
        return self.acquire()

    def acquire(self,seq=1):return self.resources.acquire(self.execution['id'],self.lease['id'],{'seq':seq,'capability_id':'code_execution'})
    def call(self,seq=2,source='print(42)',**extra):return self.tools.call(self.execution['id'],self.lease['id'],{'seq':seq,'op':'code.execute','source':source}|extra)

    def test_pinned_template_budget_context_and_replay_do_not_repeat_execution(self):
        self.ready();result=self.call();self.assertEqual(result,self.call());self.adapter.execute.assert_called_once()
        _,context,_=self.domain.prepare(self.execution)
        self.assertEqual(context['capabilities']['code_execution']['operations'],['execute'])
        binding=json.loads(self.store.query('SELECT binding_json FROM publication_harness')[0]['binding_json'])
        self.assertEqual(binding['managed']['bindings']['code_execution']['template_id'],self.code_template)
        self.assertEqual(binding['managed']['budget']['max_children'],1)
        with self.assertRaises(Conflict):self.call(3)
        with self.assertRaises(Conflict):self.call(source='print(99)')
        self.assertNotIn('print(42)',json.dumps(self.store.query('SELECT * FROM events')))

    def test_undeclared_code_missing_permission_or_wrong_template_never_allocates(self):
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE permission='capability:code'")
        with self.assertRaises(Denied):self.publish(self.selected())
        with self.store.tx() as con:con.execute("INSERT INTO owner_grants VALUES('alice','capability:code')")
        value=self.selected();value['managed_templates']['code_execution']=self.template['id']
        with self.assertRaises((ValueError,Conflict)):self.publish(value)
        self.pub,self.execution,self.lease=self.running(self.selection())
        with self.assertRaises(Denied):self.acquire()
        self.assertEqual(self.adapter.calls,[])

    def test_wrong_profile_and_adapter_digest_rejected(self):
        with patch.dict(IMPLEMENTATIONS,{'code-managed-v1':self.definition|{'profile_ref':'wrong'}}):
            with self.assertRaises(ValueError):self.publish(self.selected())
        self.ready();self.adapter.implementation_sha256='sha256:'+'f'*64
        with self.assertRaises(Conflict):self.call()
        self.adapter.execute.assert_not_called()

    def test_cached_results_are_hidden_after_revoke_and_revoke_during_execution(self):
        self.ready()
        def revoked(*args,**kw):
            with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE permission='capability:code'")
            return {'text':'private code output'}
        self.adapter.execute.side_effect=revoked
        result=self.call();self.assertEqual(result['error'],'AUTHORIZATION_CHANGED')
        self.assertNotIn('private code output',json.dumps(result))
        with self.assertRaises(Denied):self.call()
        self.assertEqual(self.adapter.execute.call_count,1)

    def test_unknown_and_process_death_never_retry_or_allow_other_capabilities(self):
        self.ready();self.adapter.execute.side_effect=SystemExit('interrupted')
        with self.assertRaises(SystemExit):self.call()
        self.assertEqual(self.call()['error'],'RESULT_UNKNOWN')
        for action in [lambda:self.call(3),lambda:self.acquire(3),lambda:Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':3,'op':'get','key':'k'}),lambda:ExternalCapabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':3,'op':'mcp.list'})]:
            with self.assertRaises(Conflict):action()
        self.assertEqual(self.adapter.execute.call_count,1)

    def test_definite_timeout_allows_memory_next_but_no_second_code_execution(self):
        self.ready();self.adapter.execute.return_value={'status':'timeout','exit_code':None,'text':'','truncated':False}
        self.assertEqual(self.call()['result']['status'],'timeout')
        self.assertTrue(Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':3,'op':'get','key':'k'})['ok'])
        with self.assertRaises(Conflict):self.call(4)
        self.assertEqual(self.store.query('SELECT status FROM managed_tool_calls')[0]['status'],'OK')

    def test_escaped_code_output_is_bounded_for_mailbox_and_cache(self):
        self.ready();self.adapter.execute.return_value={'status':'completed','exit_code':0,'text':'\x00'*4096,'truncated':False}
        response=self.call()
        self.assertTrue(response['ok']);self.assertTrue(response['result']['truncated'])
        self.assertLessEqual(len(json.dumps(response,ensure_ascii=False).encode()),16384)
        self.assertEqual(response,self.call());self.assertEqual(self.adapter.execute.call_count,1)

    def test_source_bounds_and_forged_fields_rejected_before_intent(self):
        self.ready()
        for source in ['',None,'\x00','界'*2731]:
            with self.assertRaises(ValueError):self.call(source=source)
        for field in ['owner','resource_id','timeout_seconds','command']:
            with self.assertRaises(ValueError):self.call(**{field:'forged'})
        self.assertFalse(self.store.query('SELECT * FROM managed_tool_calls'));self.adapter.execute.assert_not_called()
        self.assertTrue(self.call(source="print('"+'a'*5000+"')")['ok'])

    def test_cancel_propagates_check_and_records_unknown_before_worker_interruption(self):
        self.ready()
        def execute(*args,check):check();raise ProvisionAbort('USER_CANCELED')
        self.adapter.execute.side_effect=execute
        with self.assertRaises(ProvisionAbort):self.call()
        self.assertEqual(self.store.query('SELECT status FROM managed_tool_calls')[0]['status'],'UNKNOWN')

    def test_mailbox_dispatches_real_code_request_shape_and_shared_sequence(self):
        self.pub,self.execution,self.lease=self.running(self.selected())
        instance=Mock();mailbox=Mailbox(self.store,self.execution,self.lease,instance,managed_adapters=self.adapters)
        for request in [{'seq':1,'op':'code.acquire'},{'seq':2,'op':'code.execute','source':'print(42)'}]:
            def execute(command):
                if command[-1]==mailbox.read:return Mock(exit_code=0,output=base64.b64encode(json.dumps(request).encode()))
                self.assertTrue(json.loads(base64.b64decode(command[-1]))['ok']);return Mock(exit_code=0,output=b'')
            instance.exec_run.side_effect=execute;mailbox.poll()
        with self.assertRaises(Conflict):Capabilities(self.store).call(self.execution['id'],self.lease['id'],{'seq':2,'op':'get','key':'k'})
        self.assertEqual(self.adapter.execute.call_count,1)

    def test_standard_compiler_only_offers_declared_code_tool_and_limits_catalog(self):
        value=compile_manifest(self.selected(standard=True)['declaration'])
        self.assertIn('code_execute',[t['name'] for t in value['model_tools']])
        with patch.dict(CAPABILITIES,{'browser':CAPABILITIES['browser']|{'state':'implemented'}}):
            declaration=self.selected(standard=True)['declaration']
            for cap in declaration['capabilities']:
                if cap['capability_id']=='workspace':cap['operations']=['read_file','write_file','summarize_csv']
            declaration['capabilities'].append({'capability_id':'browser','implementation_id':CAPABILITIES['browser']['implementation_id'],'operations':['navigate','extract']})
            with self.assertRaisesRegex(ValueError,'catalog exceeds limit'):compile_manifest(declaration)
        for source in ['', '\x00','界'*2731]:
            with self.assertRaises(ValueError):protocol.arguments('code_execute',{'source':source})
        with self.assertRaises(ValueError):protocol.arguments('code_execute',{'source':'pass','command':'sh'})


class CodeGuest(unittest.TestCase):
    def test_sdk_encodes_large_code_without_identity_or_timeout_fields(self):
        sdk=runpy.run_path('provider/capability_client_v2.py');call=sdk['call']
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);call.__globals__['_root']=root
            for seq,op,source in [(1,'code.acquire',None),(2,'code.execute',"print('"+'x'*7000+"')")]:
                (root/'capability-response.json').write_text(json.dumps({'seq':seq,'ok':True}))
                self.assertTrue(call(op,source)['ok'])
                body=json.loads((root/'capability-request.json').read_text())
                self.assertEqual(set(body),{'seq','op'} if source is None else {'seq','op','source'})
                if source is not None:self.assertEqual(body['source'],source)

    def loop(self,*,allowed=True,fail_allocate=False,timeout=False):
        calls=[];models=[]
        context={'capabilities':{'code_execution':{'operations':['execute']}},'harness':{'allowed_tools':['code_execute'] if allowed else []},'history':[],
                 'input':{'text':'Compute a result'},'snapshot':{'system':''}}
        def call(op,key=None,**kw):
            calls.append(op)
            if op=='model.call':
                models.append(copy.deepcopy(kw));protocol.validate({'seq':len(calls),'op':op,**kw})
                if allowed and len(models)<=2:return {'ok':True,'content':[{'type':'tool_use','id':'code'+str(len(models)),'name':'code_execute','input':{'source':'print(42)'}}],'stop_reason':'tool_use'}
                return {'ok':True,'content':[{'type':'text','text':'Complete'}],'stop_reason':'end_turn'}
            if op=='code.acquire':return {'ok':not fail_allocate}
            if op=='code.execute':return {'ok':True,'result':{'status':'timeout' if timeout else 'completed','exit_code':None if timeout else 0,'text':'\x00\n界'*4000,'truncated':False}}
            raise AssertionError(op)
        def runtime(path):return {'call':call} if path.endswith('capability_client.py') else vars(protocol)
        out=io.StringIO()
        with patch('runpy.run_path',side_effect=runtime),patch('sys.stdin',io.StringIO(json.dumps(context))),patch('sys.stdout',out):
            exec(compile(Path('examples/standard_loop/agent.py').read_text(),'<loop>','exec'),{})
        return calls,models,json.loads(out.getvalue())

    def test_standard_loop_acquires_once_bounds_untrusted_result_and_refuses_second_code(self):
        calls,models,result=self.loop()
        self.assertEqual(calls.count('code.execute'),1);self.assertEqual(calls.count('code.acquire'),1)
        self.assertEqual([t['name'] for t in models[0]['tools']],['code_execute'])
        raw=models[1]['messages'][-1]['content'][0]['content'];self.assertLessEqual(len(raw.encode()),2048)
        self.assertTrue(json.loads(raw)['truncated'])
        self.assertEqual([x['status'] for x in result['result']['tool_events']],['OK','FAILED'])

    def test_undeclared_code_is_not_offered_or_allocated(self):
        calls,models,_=self.loop(allowed=False);self.assertEqual(calls,['model.call']);self.assertEqual(models[0]['tools'],[])

    def test_allocation_and_definite_timeout_are_tool_errors(self):
        for options in [{'fail_allocate':True},{'timeout':True}]:
            calls,models,result=self.loop(**options)
            self.assertTrue(models[1]['messages'][-1]['content'][0]['is_error'])
            self.assertTrue(all(x['status']=='FAILED' for x in result['result']['tool_events']))
            if options.get('fail_allocate'):self.assertNotIn('code.execute',calls)
