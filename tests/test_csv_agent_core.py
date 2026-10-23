import base64, concurrent.futures, importlib.util, json, pathlib, tempfile, unittest
from provider.db import Store, Conflict
from provider.products import Products, Denied
from provider.agent_domain import Missing

path=pathlib.Path(__file__).resolve().parents[1]/'examples/csv-report-agent/agent.py'
spec=importlib.util.spec_from_file_location('csv_agent',path);agent=importlib.util.module_from_spec(spec);spec.loader.exec_module(agent)

class AgentTests(unittest.TestCase):
 def test_exact_statistics_limits_and_csv_shape(self):
  s=agent.summarize_csv(agent.read_table(b'item,amount,quantity\na,0.1,2\nb,0.2,\n'))
  self.assertEqual(s['numeric']['amount']['sum'],'0.3');self.assertEqual(s['numeric']['quantity']['missing'],1)
  for raw in [b'',b'a,a\n1,2\n',b'a,b\n1\n',b'a\n"bad\n',b'a\n'+b'1\n'*201]:
   with self.assertRaises(ValueError):agent.read_table(raw)
  for raw in [b'a\nNaN\n',b'a\nInfinity\n',b'a\n1e99\n',b'a\n1e-99\n',b'a\ntext\n']:
   with self.assertRaises(ValueError):agent.summarize_csv(agent.read_table(raw))
 def test_model_drives_tool_report_and_history_continuity(self):
  with tempfile.TemporaryDirectory() as tmp:
   work=pathlib.Path(tmp);(work/'data.csv').write_text('item,amount\na,0.1\nb,0.2\n');memory=None
   def call(op,key=None,value=None,**kw):
    nonlocal memory
    if op=='get':return {'ok':True,'value':memory}
    if op=='put':memory=value;return {'ok':True}
    self.assertEqual(kw['tools'],[agent.TOOL])
    if len(kw['messages'])==1:return {'ok':True,'real_model_call':True,'content':[{'type':'tool_use','id':'tool1','name':'summarize_csv','input':{}}]}
    tool=json.loads(kw['messages'][-1]['content'][0]['content']);self.assertEqual(tool['numeric']['amount']['sum'],'0.3')
    return {'ok':True,'real_model_call':True,'content':[{'type':'text','text':'金额合计0.3。'}]}
   c={'input':{},'workspace':{'path':tmp}}
   first=agent.execute(c,call);second=agent.execute(c,call)
   self.assertEqual((first['result']['runs'],second['result']['runs']),(1,2))
   self.assertEqual(second['result']['previous_memory']['runs'],1)
   self.assertFalse(second['result']['comparison']['dataset_changed'])
   self.assertTrue(any(x['kind']=='local_tool' for x in second['result']['trace']))
   self.assertEqual(json.loads((work/'history.json').read_text())['runs'],2)
   self.assertIn('0.3',(work/'report.md').read_text())
 def test_model_failure_or_refusal_never_produces_success_files(self):
  with tempfile.TemporaryDirectory() as tmp:
   work=pathlib.Path(tmp);(work/'data.csv').write_text('amount\n1\n')
   def call(op,*args,**kwargs):return {'ok':True,'value':None} if op=='get' else {'ok':True,'real_model_call':True,'content':[{'type':'text','text':'guess'}]}
   with self.assertRaises(RuntimeError):agent.execute({'input':{},'workspace':{'path':tmp}},call)
   self.assertFalse((work/'report.md').exists());self.assertFalse((work/'history.json').exists())
   def fail(op,*args,**kwargs):return {'ok':True,'value':None} if op=='get' else {'ok':False,'error':'DOWNSTREAM_FAILED'}
   with self.assertRaises(RuntimeError):agent.execute({'input':{},'workspace':{'path':tmp}},fail)
   self.assertFalse((work/'report.md').exists())
 def test_model_schema_is_pinned_and_runtime_tool_compatible(self):
  from provider.model_backend import validate
  req={'messages':[{'role':'user','content':'test'}],'tools':[agent.TOOL]};validate(req)
  for tool in [agent.TOOL|{'name':'exec'},agent.TOOL|{'input_schema':{'type':'object','properties':{'filename':{'type':'string'}}}}]:
   with self.assertRaises(ValueError):validate(req|{'tools':[tool]})

class UploadTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=Store(self.tmp.name);self.store.init();self.store.seed_users({x:{'token':x*40,'role':'user','grants':['register','publish','invoke','workspace_write']} for x in ['alice','bob']});self.p=Products(self.store)
  source=b'print(1)';import hashlib
  a=self.p.register('alice',{'name':'csv','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1'},'reg')
  self.pub=self.p.publish('alice',a['id'],{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':[],'mcp_tools':[],'model':False},'pub')
  self.payload={'expected_workspace_revision':0,'csv_text':'amount\n1\n'}
 def tearDown(self):self.tmp.cleanup()
 def test_upload_concurrent_replay_conflict_and_preservation(self):
  with concurrent.futures.ThreadPoolExecutor(4) as e:results=list(e.map(lambda _:self.p.upload_csv('alice',self.pub['id'],self.payload,'same'),range(4)))
  self.assertEqual({x['revision'] for x in results},{1})
  with self.assertRaises(Conflict):self.p.upload_csv('alice',self.pub['id'],self.payload|{'csv_text':'amount\n2\n'},'same')
  with self.assertRaises(Conflict):self.p.upload_csv('alice',self.pub['id'],self.payload,'new')
  from provider.agent_domain import AgentDomain
  ws=AgentDomain(self.store);d=ws.get_workspace('alice',self.pub['workspace_id']);ws.update_workspace('alice',d['id'],1,d['files']|{'report.md':base64.b64encode(b'old report').decode()})
  r=self.p.upload_csv('alice',self.pub['id'],self.payload|{'expected_workspace_revision':2},'replace');self.assertEqual(r['revision'],3)
  self.assertIn('report.md',ws.get_workspace('alice',d['id'])['files'])
 def test_upload_owner_grant_busy_size_and_no_mutation_on_failure(self):
  with self.assertRaises(Missing):self.p.upload_csv('bob',self.pub['id'],self.payload,'foreign')
  with self.store.tx() as c:c.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='workspace_write'")
  with self.assertRaises(Denied):self.p.upload_csv('alice',self.pub['id'],self.payload,'no-grant')
  with self.store.tx() as c:c.execute("INSERT INTO owner_grants VALUES('alice','workspace_write')")
  self.p.submit('alice',self.pub['id'],{'expected_workspace_revision':0,'input':{}},'run')
  with self.assertRaises(Conflict):self.p.upload_csv('alice',self.pub['id'],self.payload,'busy')
  for text in ['中'*5000,'x\0y','']:
   with self.assertRaises(ValueError):self.p.upload_csv('alice',self.pub['id'],self.payload|{'csv_text':text},'invalid')
  self.assertEqual(self.p.get('alice',self.pub['id'])['workspace']['revision'],0)

if __name__=='__main__':unittest.main()
