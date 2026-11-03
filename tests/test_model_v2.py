import copy,json,tempfile,unittest
from unittest.mock import patch
from provider import model_protocol_v2 as protocol
from provider.external_capabilities import ExternalCapabilities
from provider.capabilities import Capabilities
from provider.db import Conflict
from tests import test_conversations_core as core

class Protocol(unittest.TestCase):
 def request(self):return {'seq':1,'op':'model.call','messages':[{'role':'user','content':'hello'}],'tools':[]}
 def test_large_request_and_utf8_boundary(self):
  r=self.request();r['system']='指令'*600;r['messages'][0]['content']='中'*5000
  protocol.validate(r);self.assertGreater(len(protocol.encode(r,65536)),4096)
  r['messages'][0]['content']='x'*65536
  with self.assertRaises(ValueError):protocol.validate(r)
 def test_duplicate_nonfinite_depth_and_unknown_fields(self):
  for raw in [b'{"x":1,"x":2}',b'{"x":NaN}',b'{"x":1e999}',b'\xff',b'['*30+b']'*30]:
   with self.assertRaises(ValueError):protocol.decode(raw,65536)
  for field in ['owner','token','protocol','base_url']:
   with self.assertRaises(ValueError):protocol.validate(self.request()|{field:'private'})
 def test_tool_pairing_and_safe_arguments(self):
  r=self.request();r['tools']=[protocol.TOOL_CATALOG['read_file']]
  r['messages'] += [{'role':'assistant','content':[{'type':'tool_use','id':'call1','name':'read_file','input':{'name':'data.csv'}}]}, {'role':'user','content':[{'type':'tool_result','tool_use_id':'call1','content':'result'}]}]
  protocol.validate(r)
  for mutation in [lambda x:x['messages'][-1]['content'][0].update(tool_use_id='foreign'),lambda x:x['messages'][-1]['content'][0].update(content='x'*2049),lambda x:x['messages'][1]['content'][0]['input'].update(name='../secret')]:
   bad=copy.deepcopy(r);mutation(bad)
   with self.assertRaises(ValueError):protocol.validate(bad)
  with self.assertRaises(ValueError):protocol.validate(r|{'messages':r['messages'][:-1]})
 def test_catalog_and_hidden_reasoning_rejected(self):
  r=self.request();r['tools']=[copy.deepcopy(protocol.TOOL_CATALOG['read_file'])];r['tools'][0]['input_schema']['additionalProperties']=True
  with self.assertRaises(ValueError):protocol.validate(r)
  r=self.request();r['messages'][0]['content']=[{'type':'thinking','thinking':'PRIVATE'}]
  with self.assertRaises(ValueError):protocol.validate(r)
 def test_response_validation_and_no_supplier_metadata(self):
  data={'type':'message','model':'test','stop_reason':'end_turn','content':[{'type':'text','text':'中文'*1000}],'usage':{'input_tokens':1},'secret':'PRIVATE'}
  value=protocol.normalize(data,[]);self.assertNotIn('PRIVATE',json.dumps(value))
  self.assertGreater(len(protocol.encode(value,16384)),4096)
  data['content']=[{'type':'thinking','thinking':'private'}]
  with self.assertRaises(ValueError):protocol.normalize(data,[])
 def test_message_count_and_schema(self):
  r=self.request();r['messages']=[{'role':'user','content':'x'}]*48;protocol.validate(r)
  r['messages'].append({'role':'user','content':'x'})
  with self.assertRaises(ValueError):protocol.validate(r)
  for name in protocol.TOOL_CATALOG:
   r=self.request();r['tools']=[protocol.TOOL_CATALOG[name]];protocol.validate(r)

class Gateway(unittest.TestCase):
 setUpBase=core.ConversationsCore.setUp
 tearDown=core.ConversationsCore.tearDown
 def setUp(self):
  self.setUpBase();self.users['alice']['grants'].append('model:deepseek-anthropic-v1');self.store.seed_users(self.users)
  pub=self.domain.publish('alice',self.product['id'],self.policy|{'model':True},'system','model')
  conv=self.domain.create('alice',pub['id'],'model');self.conv=conv
  turn=core.ConversationsCore.submit(self);self.eid=turn['execution_id'];self.execution,self.lease=self.store.admit()
  self.store.set_lease(self.lease['id'],'READY');self.store.transition(self.eid,'RUNNING');self.calls=0
  def backend(request,check):
   self.calls+=1;check()
   if request['op']=='mcp.list':return {'tools':[{'name':'runtime_info'}]}
   if request['op']=='mcp.call':return {'result':{'memory_mb':768}}
   return {'content':[{'type':'text','text':'中'*2000}],'stop_reason':'end_turn','model':'test','usage':{'input_tokens':1},'real_model_call':True}
  self.external=ExternalCapabilities(self.store,backend)
 def request(self,seq=1):return {'seq':seq,'op':'model.call','messages':[{'role':'user','content':'中'*2000}],'tools':[],'system':'s'*2000}
 def call(self,r):return self.external.call(self.eid,self.lease['id'],r)
 def test_large_response_and_idempotency(self):
  r=self.request();result=self.call(r);self.assertTrue(result['ok']);self.assertEqual(self.call(r),result);self.assertEqual(self.calls,1)
  with self.assertRaises(Conflict):self.call(r|{'system':'different'})
 def test_combined_budget_and_model_quota(self):
  for seq in range(1,7):self.assertTrue(self.call(self.request(seq))['ok'])
  self.assertEqual(self.call(self.request(7))['error'],'MODEL_CALL_QUOTA');self.assertEqual(self.calls,6)
  for seq in range(8,25):self.assertTrue(Capabilities(self.store).call(self.eid,self.lease['id'],{'seq':seq,'op':'get','key':'x'})['ok'])
  with self.assertRaises(ValueError):self.call(self.request(25))
 def test_unknown_never_reissued_or_overtaken(self):
  def crash(*args):self.calls+=1;raise KeyboardInterrupt()
  self.external.backend=crash
  with self.assertRaises(KeyboardInterrupt):self.call(self.request())
  self.assertEqual(self.call(self.request())['error'],'RESULT_UNKNOWN')
  with self.assertRaises(Conflict):self.call(self.request(2))
  with self.assertRaises(Conflict):Capabilities(self.store).call(self.eid,self.lease['id'],{'seq':2,'op':'get','key':'x'})
  self.assertEqual(self.calls,1)
 def test_revocation_blocks_cached_private_result(self):
  self.call(self.request())
  with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='model:deepseek-anthropic-v1'")
  result=self.call(self.request());self.assertEqual(result['error'],'CONNECTION_REVOKED');self.assertNotIn('content',result)
 def test_mcp_budget_and_cross_kind_sequence(self):
  for seq in range(1,9):self.assertTrue(self.call({'seq':seq,'op':'mcp.list'})['ok'])
  self.assertEqual(self.call({'seq':9,'op':'mcp.list'})['error'],'TOOL_CALL_QUOTA');self.assertEqual(self.calls,8)
  with self.assertRaises(Conflict):Capabilities(self.store).call(self.eid,self.lease['id'],{'seq':8,'op':'get','key':'x'})
 def test_supplier_invalid_response_is_sanitized(self):
  self.external.backend=lambda *args:{'content':[{'type':'thinking','thinking':'PRIVATE'}],'stop_reason':'end_turn','model':'test','usage':{},'real_model_call':True}
  result=self.call(self.request());self.assertEqual(result['error'],'DOWNSTREAM_FAILED');self.assertNotIn('PRIVATE',json.dumps(self.store.query('SELECT response_json FROM external_calls')))
 def test_guest_cannot_select_protocol_or_namespace(self):
  for field in ['protocol','owner','namespace_id','connection_id']:
   with self.assertRaises(ValueError):self.call(self.request()|{field:'foreign'})
 def test_legacy_model_binding_cannot_add_managed_tools(self):
  for name in ['browser_extract','code_execute','remote_runtime_info','remote_workspace_rules','long_memory_get','long_memory_put','long_memory_delete']:
   request=self.request();request['tools']=[protocol.TOOL_CATALOG[name]]
   with self.assertRaises(ValueError):self.call(request)
  self.assertEqual(self.calls,0)
  self.assertFalse(self.store.query('SELECT * FROM external_calls'))

if __name__=='__main__':unittest.main(verbosity=2)
