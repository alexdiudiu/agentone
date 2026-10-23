import base64,hashlib,json,os,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from provider.agent_domain import AgentDomain,PROTOCOL
from provider.capabilities import Capabilities
from provider.container_trust import approve,require,enforce_execution
from provider.db import Store
from provider.dependencies import ProvisionAbort
from provider.external_capabilities import ExternalCapabilities
from provider.planner import PlanningError,plan
from provider.worker import Worker

class ContainerTrustTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name);self.policy=self.root/'catalog.json'
  self.env=patch.dict(os.environ,{'PROVIDER_CONTAINER_TRUST':str(self.policy)});self.env.start()
  self.store=Store(self.root/'db');self.store.init();self.store.seed_users({x:{'role':'user','token':x*40} for x in ('a','b')})
  self.domain=AgentDomain(self.store);asset=self.domain.asset('a','trusted');code=b'print(1)'
  self.version=self.domain.version('a',asset['id'],base64.b64encode(code).decode(),hashlib.sha256(code).hexdigest(),PROTOCOL)
  self.ws=self.domain.workspace('a','ws');self.memory=Capabilities(self.store).create('a','mem')
  self.grant={'approval_id':'review-1','owner':'a','version_id':self.version['id'],'source_sha256':self.version['sha256'],'dependency_profile':'stdlib-v1','dependency_sha256':None}
  self.write([self.grant]);self.config={'runtime_kind':'container','required_isolation':'any','timeout_seconds':30}
 def tearDown(self):self.env.stop();self.tmp.cleanup()
 def write(self,entries):
  # Atomic rename must be seen on every operation, rather than cached approval.
  tmp=self.policy.with_suffix('.tmp');tmp.write_text(json.dumps({'version':1,'approvals':entries}));tmp.replace(self.policy)
 def revision(self,**config):return self.domain.revision('a',self.version['id'],self.ws['id'],{**self.config,**config},{'namespace_id':self.memory['id'],'operations':['get','put']},{'server_id':'runtime-docs-v1','tools':['runtime_info']})
 def running(self):
  rev=self.revision();eid=self.domain.submit('a',rev['id'],0,{},'run');row,lease=self.store.admit();self.store.set_lease(lease['id'],'READY');self.store.transition(eid,'RUNNING');return rev,eid,row,lease
 def test_exact_approval_and_explicit_shared_kernel(self):
  rev=self.revision();self.assertEqual(json.loads(rev['config_json'])['_container_approval'],self.grant)
  eid=self.domain.submit('a',rev['id'],0,{},'one');request=json.loads(self.store.query('SELECT request_json FROM infra_executions')[0]['request_json'])
  self.assertEqual(request['_plan']['runtime_kind'],'container');self.assertEqual(request['_plan']['memory_mb'],512)
  with self.assertRaises(PlanningError):self.revision(required_isolation='dedicated_kernel')
  with self.assertRaises(PlanningError):self.revision(runtime_kind='auto')
  with self.assertRaises(ValueError):self.revision(_container_approval=self.grant)
 def test_missing_foreign_and_digest_or_dependency_drift(self):
  for changes in ({'owner':'b'},{'version_id':'av-other'},{'source_sha256':'0'*64},{'dependency_profile':'langgraph-v1','dependency_sha256':'1'*64}):
   self.write([{**self.grant,**changes}])
   with self.assertRaises(ValueError):self.revision()
  self.policy.unlink()
  with self.assertRaises(ValueError):self.revision()
  self.policy.write_text('{bad')
  with self.assertRaises(ValueError):self.revision()
 def test_request_cannot_spoof_refs_or_owner(self):
  rev,eid,row,lease=self.running();request=json.loads(row['request_json'])
  for refs in ({**request['_agent'],'sha256':'0'*64},{**request['_agent'],'dependency_profile':'langgraph-v1'}):
   with self.assertRaises(ValueError):require(self.grant,refs,'a')
  with self.assertRaises(ValueError):require(self.grant,request['_agent'],'b')
  with self.assertRaises(PlanningError):plan({**self.config,'task_kind':'byo_agent','trusted':True})
 def test_queued_revocation_allocates_nothing_but_retry_is_stable(self):
  rev=self.revision();eid=self.domain.submit('a',rev['id'],0,{},'run');self.write([])
  self.assertEqual(self.domain.submit('a',rev['id'],0,{},'run'),eid)
  self.assertIsNone(self.store.admit());self.assertEqual(self.store.query('SELECT * FROM runtime_leases'),[])
  self.assertEqual(self.store.query('SELECT error FROM infra_executions')[0]['error'],'CONTAINER_TRUST_REVOKED')
  with self.assertRaises(PlanningError):self.domain.submit('a',rev['id'],0,{},'new')
 def test_revocation_blocks_memory_and_mcp_cache(self):
  rev,eid,row,lease=self.running();cap=Capabilities(self.store)
  cap.call(eid,lease['id'],{'seq':1,'op':'put','key':'x','value':1})
  calls=[]
  ext=ExternalCapabilities(self.store,lambda req,check:(calls.append(req) or {'tools':[{'name':'runtime_info'}]}))
  ext.call(eid,lease['id'],{'seq':2,'op':'mcp.list'});self.write([])
  with self.assertRaises(ProvisionAbort):cap.call(eid,lease['id'],{'seq':1,'op':'put','key':'x','value':1})
  with self.assertRaises(ProvisionAbort):ext.call(eid,lease['id'],{'seq':2,'op':'mcp.list'})
  self.assertEqual(len(calls),1);self.assertEqual(Capabilities(self.store).get('a',self.memory['id'])['document_count'],1)
 def test_revocation_during_downstream_discards_result(self):
  rev,eid,row,lease=self.running()
  def backend(req,check):self.write([]);return {'tools':[{'name':'runtime_info'}]}
  with self.assertRaises(ProvisionAbort):ExternalCapabilities(self.store,backend).call(eid,lease['id'],{'seq':1,'op':'mcp.list'})
  self.assertEqual(self.store.query('SELECT status FROM external_calls')[0]['status'],'PENDING')
 def test_worker_rechecks_before_create_and_releases_lease(self):
  rev,eid,row,lease=self.running();self.write([]);calls=[]
  class Backend:
   def create(self,lease):calls.append('create');raise AssertionError('must not create')
   def destroy(self,lease):calls.append('destroy')
  with self.assertLogs('provider.worker',level='ERROR'):Worker(self.store,Backend()).run_one(row,lease)
  self.assertEqual(calls,['destroy']);self.assertEqual(self.store.query('SELECT state FROM runtime_leases')[0]['state'],'RELEASED')
  self.assertEqual(self.store.query('SELECT error FROM infra_executions')[0]['error'],'CONTAINER_TRUST_REVOKED')
 def test_revoked_result_never_commits_workspace(self):
  rev,eid,row,lease=self.running();self.store.transition(eid,'COLLECTING');self.write([])
  with self.assertRaises(ProvisionAbort):self.domain.complete(row,{}, {'x':base64.b64encode(b'x').decode()},True,'')
  self.assertEqual(self.domain.get_workspace('a',self.ws['id'])['revision'],0)
 def test_legacy_vm_and_csv_ignore_absent_catalog(self):
  self.policy.unlink();self.revision(runtime_kind='vm',required_isolation='dedicated_kernel')
  self.assertEqual(plan({'runtime_kind':'container','task_kind':'csv_summary','timeout_seconds':30})['runtime_kind'],'container')
