import base64,hashlib,json,tempfile,time,unittest
from provider.agent_domain import AgentDomain,PROTOCOL,Missing
from provider.capabilities import Capabilities
from provider.external_capabilities import ExternalCapabilities
from provider.sessions import Sessions
from provider.db import Store,Conflict

class ExternalTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=Store(self.tmp.name);self.store.init();self.store.seed_users({x:{'role':'user','token':x*40} for x in ('a','b','user-a')})
  self.agent=AgentDomain(self.store);self.owner='user-a';a=self.agent.asset(self.owner,'test');code=b'print(1)'
  self.version=self.agent.version(self.owner,a['id'],base64.b64encode(code).decode(),hashlib.sha256(code).hexdigest(),PROTOCOL)
  self.ws=self.agent.workspace(self.owner,'ws');self.mem=Capabilities(self.store).create(self.owner,'memory')
  self.config={'runtime_kind':'vm','required_isolation':'dedicated_kernel','timeout_seconds':60}
  self.rev=self.agent.revision(self.owner,self.version['id'],self.ws['id'],self.config,{'namespace_id':self.mem['id'],'operations':['get','put']},{'server_id':'runtime-docs-v1','tools':['runtime_info']},{'connection_id':'deepseek-anthropic-v1'})
  self.session=Sessions(self.store).create(self.owner,'session',self.ws['id'])
  self.eid=self.agent.submit(self.owner,self.rev['id'],0,{},'run',self.session['id']);self.execution,self.lease=self.store.admit();self.store.set_lease(self.lease['id'],'READY');self.store.transition(self.eid,'RUNNING')
  self.calls=0
  def backend(request,check):
   self.calls+=1;check()
   return {'tools':[{'name':'runtime_info'},{'name':'workspace_rules'}]} if request['op']=='mcp.list' else {'result':{'memory_mb':768},'sdk_version':'test'}
  self.external=ExternalCapabilities(self.store,backend)
 def tearDown(self):self.tmp.cleanup()
 def call(self,seq=1,op='mcp.call',**kw):
  request={'seq':seq,'op':op}
  if op=='mcp.call':request.update(tool='runtime_info',arguments={'kind':'vm'})
  request.update(kw);return self.external.call(self.eid,self.lease['id'],request)
 def test_scope_allowlist_cache_and_cross_kind_sequence(self):
  self.assertEqual(self.call(op='mcp.list')['tools'],[{'name':'runtime_info'}]);self.assertEqual(self.calls,1)
  self.call(op='mcp.list');self.assertEqual(self.calls,1)
  with self.assertRaises(Conflict):self.call()
  self.assertEqual(self.call(2,tool='workspace_rules',arguments={})['error'],'TOOL_NOT_ALLOWED');self.assertEqual(self.calls,1)
  memory=Capabilities(self.store);memory.call(self.eid,self.lease['id'],{'seq':3,'op':'put','key':'x','value':1})
  self.call(4);self.assertEqual(self.calls,2)
  with self.assertRaises(Conflict):memory.call(self.eid,self.lease['id'],{'seq':4,'op':'get','key':'x'})
  with self.assertRaises(Conflict):self.call(3)
 def test_model_connection_revocation_blocks_dispatch_and_cached_result(self):
  self.external.backend=lambda request,check:{'content':[{'type':'text','text':'private'}]}
  request={'seq':1,'op':'model.call','messages':[{'role':'user','content':'test'}],'tools':[]}
  self.assertTrue(self.external.call(self.eid,self.lease['id'],request)['ok'])
  with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner=? AND permission='model:deepseek-anthropic-v1'",(self.owner,))
  self.assertEqual(self.external.call(self.eid,self.lease['id'],request)['error'],'CONNECTION_REVOKED')
  self.assertEqual(self.external.call(self.eid,self.lease['id'],request|{'seq':2})['error'],'CONNECTION_REVOKED')
 def test_pending_unknown_is_never_reissued(self):
  def crash(*args):raise KeyboardInterrupt()
  self.external.backend=crash
  with self.assertRaises(KeyboardInterrupt):self.call()
  self.assertEqual(self.call()['error'],'RESULT_UNKNOWN')
 def test_revoke_before_and_during_dispatch_discards_result(self):
  def revoke(request,check):self.external.revoke(self.owner,self.rev['id'],'mcp');return {'result':'private'}
  self.external.backend=revoke;self.assertEqual(self.call()['error'],'BINDING_REVOKED')
  self.assertNotIn('private',self.store.query('SELECT response_json FROM external_calls')[0]['response_json'])
  self.assertEqual(self.call(2)['error'],'BINDING_REVOKED')
  with self.assertRaises(Missing):self.external.revoke('b',self.rev['id'],'mcp')
 def test_cancel_during_dispatch_and_expiry(self):
  def cancel(request,check):self.store.cancel(self.eid);return {'result':'private'}
  self.external.backend=cancel;self.assertEqual(self.call()['error'],'EXECUTION_INACTIVE')
  with self.assertRaises(Conflict):self.call(2)
  with self.store.tx() as c:c.execute('UPDATE infra_executions SET cancel_requested=0 WHERE id=?',(self.eid,));c.execute('UPDATE runtime_leases SET expires_at=0 WHERE id=?',(self.lease['id'],))
  with self.assertRaises(Conflict):self.call(2)
 def test_failure_timeout_interrupt_audit_omit_payload(self):
  def fail(*args):raise TimeoutError('secret provider body')
  self.external.backend=fail;self.assertEqual(self.call()['error'],'DOWNSTREAM_TIMEOUT')
  self.assertNotIn('secret',json.dumps(self.store.query('SELECT detail FROM events')))
  from provider.dependencies import ProvisionAbort
  def interrupt(*args):raise ProvisionAbort('EXECUTION_TIMEOUT')
  self.external.backend=interrupt
  with self.assertRaises(ProvisionAbort):self.call(2)
  self.assertEqual(self.store.query('SELECT status FROM external_calls WHERE seq=2')[0]['status'],'INTERRUPTED')
 def test_strict_fields_schema_binding_and_model_quota(self):
  with self.assertRaises(ValueError):self.call(namespace_id='foreign')
  with self.assertRaises(ValueError):self.call(op='model.call',messages=[{'role':'user','content':'test'}],tools=[],system=123)
  with self.assertRaises(ValueError):self.call(arguments={'kind':'vm','url':'http://foreign'})
  with self.assertRaises(ValueError):self.agent.revision(self.owner,self.version['id'],self.ws['id'],self.config,None,{'server_id':'http://foreign','tools':['runtime_info']})
  with self.store.tx() as c:
   with self.assertRaises(Missing):ExternalCapabilities.bind(c,'b',self.rev['id'],'model',{'connection_id':'deepseek-anthropic-v1'})
  for seq in range(1,5):self.call(seq,op='model.call',messages=[{'role':'user','content':'test'}],tools=[],system='Caller-owned instructions')
  self.assertEqual(self.call(5,op='model.call',messages=[{'role':'user','content':'test'}],tools=[])['error'],'MODEL_CALL_QUOTA')
  self.assertEqual(self.calls,4)
 def test_session_scope_busy_closed_retry_and_workspace_mismatch(self):
  sessions=Sessions(self.store)
  with self.assertRaises(Missing):sessions.get('b',self.session['id'])
  with self.assertRaises(Conflict):sessions.close(self.owner,self.session['id'])
  self.store.transition(self.eid,'FAILED');self.store.set_lease(self.lease['id'],'RELEASED');sessions.close(self.owner,self.session['id'])
  self.assertEqual(self.agent.submit(self.owner,self.rev['id'],0,{},'run',self.session['id']),self.eid)
  with self.assertRaises(Missing):self.agent.submit(self.owner,self.rev['id'],0,{},'new',self.session['id'])
  other=self.agent.workspace(self.owner,'other');mismatch=sessions.create(self.owner,'other',other['id'])
  with self.assertRaises(ValueError):self.agent.submit(self.owner,self.rev['id'],0,{},'mismatch',mismatch['id'])
  self.assertEqual(len(sessions.get(self.owner,self.session['id'])['executions']),1)

 def test_model_request_uses_bounded_utf8_without_reescaping(self):
  from provider.model_backend import encode
  request={'seq':1,'op':'model.call','messages':[{'role':'user','content':'中文'*600}],'tools':[]}
  raw=encode(request)
  self.assertLess(len(raw),4096);self.assertGreater(len(json.dumps(request).encode()),4096)
  self.assertEqual(json.loads(raw),request)
  request['messages'][0]['content']='中'*1500
  with self.assertRaises(ValueError):encode(request)

 def test_guest_sdk_utf8_mailbox_roundtrip_near_limit(self):
  import runpy,threading
  from pathlib import Path
  module=runpy.run_path(str(Path(__file__).resolve().parents[1]/'provider/capability_client.py'))
  call=module['call'];root=Path(self.tmp.name)/'mailbox';root.mkdir();call.__globals__['_root']=root
  failures=[]
  def server():
   until=time.monotonic()+3
   while time.monotonic()<until:
    path=root/'capability-request.json'
    if path.exists():
     try:
      raw=path.read_bytes();assert len(raw)<=4096
      request=json.loads(raw);assert request['messages'][0]['content']=='中文'*600
      response={'seq':request['seq'],'ok':True,'content':'中'*1200}
      tmp=root/'response.tmp';tmp.write_text(json.dumps(response,ensure_ascii=False),encoding='utf-8');tmp.replace(root/'capability-response.json')
     except Exception as error:failures.append(error)
     return
    time.sleep(.01)
  thread=threading.Thread(target=server);thread.start()
  try:result=call('model.call',messages=[{'role':'user','content':'中文'*600}],tools=[])
  finally:thread.join(timeout=4)
  self.assertFalse(failures);self.assertEqual(result['content'],'中'*1200)
