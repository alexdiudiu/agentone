import copy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock,patch

from provider.browser_policy import CONTRACT,normalize,PolicyDenied
from provider.browser_published import PublishedBrowser,PROFILE
from provider.db import Conflict
from provider.harness_bindings import load
from provider.managed_tools import ManagedTools
from provider.drafts import Drafts
from provider.harness_contract import catalog
from provider import model_protocol_v2
from tests import test_browser_composite as composite_fixtures
from tests import test_managed_resources as managed_fixtures


class Policies(unittest.TestCase):
    def test_exact_canonical_hosts_and_no_mutation(self):
        value={'allowed_hosts':['www.example.com','example.com']};old=copy.deepcopy(value)
        self.assertEqual(normalize(value),{'allowed_hosts':['example.com','www.example.com']});self.assertEqual(value,old)

    def test_wildcard_ip_unicode_credentials_empty_and_extra_fields_rejected(self):
        for host in ['*.example.com','127.0.0.1','[::1]','EXAMPLE.com','example.com.','http://example.com','user@example.com','例子.com','a..com']:
            with self.subTest(host=host),self.assertRaises(ValueError):normalize({'allowed_hosts':[host]})
        for value in [None,{}, {'allowed_hosts':[]},{'allowed_hosts':['example.com']*2},{'allowed_hosts':['example.com'],'proxy':'private'}, {'allowed_hosts':('example.com',)}]:
            with self.subTest(value=value),self.assertRaises(ValueError):normalize(value)


class Bindings(unittest.TestCase):
    def setUp(self):
        self.fixture=managed_fixtures.ManagedResourceTests('test_freeze_includes_exact_template_and_budget_without_mutating_selection')
        self.fixture.setUp();self.addCleanup(self.fixture.doCleanups);self.addCleanup(self.fixture.tearDown)
        self.fixture.definition['policy_contract']=CONTRACT
        original=self.fixture.selected
        self.policy={'allowed_hosts':['www.example.com','example.com']}
        self.fixture.selected=lambda:original()|{'browser_policy':self.policy}

    def test_publication_is_immutable_and_allocator_only_receives_host_policy(self):
        f=self.fixture;f.start();f.acquire()
        expected={'allowed_hosts':['example.com','www.example.com']}
        self.assertEqual(f.adapter.calls[0]['browser_policy'],expected)
        self.policy['allowed_hosts'].append('later.example.com')
        with f.store.tx() as con:
            bound=load(con,'alice',f.pub['id'])
        self.assertEqual(bound['managed']['bindings']['browser']['browser_policy'],expected)
        with self.assertRaises(ValueError):f.acquire(2,browser_policy={'allowed_hosts':['other.example.com']})

    def test_policy_contract_requires_explicit_policy(self):
        selected=self.fixture.selected();selected.pop('browser_policy')
        with self.assertRaises(ValueError):self.fixture.publish(selected)

    def test_legacy_implementation_cannot_accept_a_policy(self):
        self.fixture.definition.pop('policy_contract')
        with self.assertRaises(ValueError):self.fixture.publish(self.fixture.selected())

    def test_browser_policy_without_browser_and_tampered_policy_are_rejected(self):
        f=self.fixture
        with self.assertRaises(ValueError):f.publish(f.selection()|{'browser_policy':self.policy})
        f.start()
        with f.store.tx() as con:
            row=con.execute('SELECT binding_json FROM publication_harness WHERE publication_id=?',(f.pub['id'],)).fetchone()
            value=json.loads(row[0]);value['managed']['bindings']['browser']['browser_policy']['allowed_hosts']=['other.example.com']
            con.execute('UPDATE publication_harness SET binding_json=? WHERE publication_id=?',(json.dumps(value),f.pub['id']))
        with self.assertRaises(Conflict):f.acquire()

    def test_policy_and_resource_checks_run_before_cached_extract(self):
        f=self.fixture;original=f.selected
        def selected():
            value=original();value['declaration']['capabilities'][-1]['operations']=['navigate','extract'];return value
        f.selected=selected;f.start();f.acquire()
        f.adapter.validate_resource=Mock();f.adapter.command=Mock(return_value={'text':'private'})
        tools=ManagedTools(f.store,f.coordinator.adapters)
        request={'seq':2,'op':'browser.extract'}
        self.assertTrue(tools.call(f.execution['id'],f.lease['id'],request)['ok'])
        f.adapter.validate_resource.side_effect=ValueError('journal mismatch')
        with self.assertRaises(ValueError):tools.call(f.execution['id'],f.lease['id'],request)
        self.assertEqual(f.adapter.command.call_count,1)

    def test_known_policy_denial_is_durable_and_does_not_poison_later_calls(self):
        f=self.fixture;f.start();f.acquire()
        f.adapter.validate_resource=Mock();f.adapter.command=Mock(return_value={'navigated':True})
        f.adapter.navigate=Mock(return_value={'navigated':True})
        f.adapter.validate_target=Mock(side_effect=PolicyDenied())
        tools=ManagedTools(f.store,f.coordinator.adapters)
        denied={'seq':2,'op':'browser.navigate','target':'https://not-allowed.example/'}
        first=tools.call(f.execution['id'],f.lease['id'],denied)
        self.assertEqual(first['error'],'BROWSER_POLICY_DENIED')
        self.assertEqual(tools.call(f.execution['id'],f.lease['id'],denied),first)
        f.adapter.navigate.assert_not_called()
        f.adapter.validate_target.side_effect=None
        self.assertTrue(tools.call(f.execution['id'],f.lease['id'],{'seq':3,'op':'browser.navigate','target':'https://example.com/'})['ok'])
        self.assertEqual(f.adapter.navigate.call_count,1)

    def test_standard_publication_only_offers_declared_browser_operation(self):
        f=self.fixture;selection=f.selected()
        selection['declaration']['harness_id']='standard-loop-v1'
        selection['declaration']['capabilities'].append({'capability_id':'model','implementation_id':catalog()['capabilities']['model']['implementation_id'],'operations':['call']})
        body={'name':'Policy standard','mode':'configured','source_b64':'','dependency_profile':'stdlib-v1',
              'input_mode':'text','prompt_mode':'external','system':'','policy':f.policy|{'model':True},'harness':selection}
        drafts=Drafts(f.store);draft=drafts.create('alice',body,'policy-standard')
        publication=drafts.release('alice',draft['id'],0,'publish','policy-standard-release')['publication']
        with f.store.tx() as con:binding=load(con,'alice',publication['id'])
        names=[tool['name'] for tool in binding['model_tools']]
        self.assertIn('browser_navigate',names);self.assertNotIn('browser_extract',names)


class RuntimePolicies(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.client=composite_fixtures.FakeDocker();self.adapter=PublishedBrowser(self.tmp.name,self.client)
        self.row={'id':'caplease-policy','execution_id':'execution-policy','instance_name':'aone-policy',
                  'purpose':'browser','runtime_kind':'container','template':dict(PROFILE),'browser_policy':{'allowed_hosts':['example.com']}}

    def test_journal_and_proxy_share_the_frozen_policy(self):
        self.adapter.create(self.row)
        self.assertEqual(self.adapter.load(self.row)['configuration'],{'browser_policy':self.row['browser_policy']})
        program=self.client.created[0]['entrypoint'][-1];compile(program,'<policy-proxy>','exec')
        self.assertIn("['example.com']",program)
        self.assertEqual(self.adapter.validate_target(self.row,'https://example.com/a'),'https://example.com/a')
        for url in ['https://other.example.com','http://example.com','https://example.com@127.0.0.1','https://127.0.0.1','https://example.com:8443','https://example.com/#x']:
            with self.subTest(url=url),self.assertRaises(ValueError):self.adapter.validate_target(self.row,url)

    def test_journal_policy_mismatch_denies_and_cleanup_needs_no_guest_policy(self):
        self.adapter.create(self.row)
        with self.assertRaises(ValueError):self.adapter.validate_target(self.row|{'browser_policy':{'allowed_hosts':['other.example.com']}},'https://other.example.com')
        cleanup={k:v for k,v in self.row.items() if k not in ('template','browser_policy')}
        self.assertTrue(PublishedBrowser(self.tmp.name,self.client).reconcile_and_destroy(cleanup)['creation_settled'])

    def test_missing_policy_creates_no_objects(self):
        row=dict(self.row);row.pop('browser_policy')
        with self.assertRaises(ValueError):self.adapter.create(row)
        self.assertFalse(self.client.created);self.assertEqual(set(self.client.nets),{'bridge'})


class StandardLoop(unittest.TestCase):
    def run_loop(self,ops=('navigate','extract'),allowed=('browser_navigate','browser_extract'),fail_allocate=False,adversarial_metadata=False):
        calls=[];models=[]
        context={'capabilities':{'browser':{'operations':list(ops)}},'harness':{'allowed_tools':list(allowed)},'history':[],
                 'input':{'text':'Open https://example.com/'},'snapshot':{'system':''}}
        def call(op,key=None,**kwargs):
            calls.append(op)
            if op=='model.call':
                models.append(copy.deepcopy(kwargs));model_protocol_v2.validate({'seq':len(calls),'op':op,**kwargs})
                n=len(models)
                if n<=2 and allowed:
                    name='browser_navigate' if n==1 else 'browser_extract'
                    return {'ok':True,'content':[{'type':'tool_use','id':'tool'+str(n),'name':name,'input':{'url':'https://example.com/'} if n==1 else {}}],'stop_reason':'tool_use'}
                return {'ok':True,'content':[{'type':'text','text':'Complete'}],'stop_reason':'end_turn'}
            if op=='browser.acquire':return {'ok':not fail_allocate}
            if op=='browser.navigate':return {'ok':True,'result':{'navigated':True}}
            if op=='browser.extract':return {'ok':True,'result':{'title':'\x00'*300 if adversarial_metadata else '界'*300,'url':'\x00'*1000 if adversarial_metadata else 'https://example.com/'+'a'*1000,'text':'\x00\n界'*4000}}
            raise AssertionError(op)
        def runtime(path):
            if path=='/workspace/capability_client.py':return {'call':call}
            if path=='/workspace/model_protocol_v2.py':return vars(model_protocol_v2)
            raise AssertionError(path)
        out=io.StringIO()
        with patch('runpy.run_path',side_effect=runtime),patch('sys.stdin',io.StringIO(json.dumps(context))),patch('sys.stdout',out):
            exec(compile(Path('examples/standard_loop/agent.py').read_text(),'<platform-loop>','exec'),{})
        return calls,models,json.loads(out.getvalue())

    def test_declared_tools_lazy_acquire_and_bounded_utf8_page_results(self):
        calls,models,result=self.run_loop()
        self.assertEqual(calls,['model.call','browser.acquire','browser.navigate','model.call','browser.extract','model.call'])
        self.assertEqual([t['name'] for t in models[0]['tools']],['browser_navigate','browser_extract'])
        value=models[-1]['messages'][-1]['content'][0]['content']
        self.assertLessEqual(len(value.encode()),2048);self.assertTrue(json.loads(value)['truncated'])
        self.assertEqual(result['result']['tool_calls'],2)

    def test_undeclared_browser_tools_are_never_offered_or_allocated(self):
        calls,models,_=self.run_loop(allowed=())
        self.assertEqual(calls,['model.call']);self.assertEqual(models[0]['tools'],[])

    def test_escaped_metadata_alone_cannot_stall_the_summary_bound(self):
        _,models,_=self.run_loop(adversarial_metadata=True)
        raw=models[-1]['messages'][-1]['content'][0]['content']
        self.assertLessEqual(len(raw.encode()),2048);self.assertTrue(json.loads(raw)['truncated'])

    def test_allocation_error_is_a_tool_error_and_does_not_navigate(self):
        calls,models,result=self.run_loop(fail_allocate=True)
        self.assertNotIn('browser.navigate',calls);self.assertNotIn('browser.extract',calls)
        self.assertTrue(models[1]['messages'][-1]['content'][0]['is_error'])
        self.assertTrue(all(event['status']=='FAILED' for event in result['result']['tool_events']))

    def test_model_url_protocol_and_exact_tool_schema(self):
        for url in ['http://example.com','file:///etc/passwd','https://user:pass@example.com','https://example.com:80','https://example.com/\n']:
            with self.subTest(url=url),self.assertRaises(ValueError):model_protocol_v2.arguments('browser_navigate',{'url':url})
        with self.assertRaises(ValueError):model_protocol_v2.arguments('browser_extract',{'script':'arbitrary'})
