import base64, concurrent.futures, hashlib, json, tempfile, unittest
from provider.db import Store, Conflict
from provider.products import Products, Denied
from provider.agent_domain import Missing, Quota

class ProductTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=Store(self.tmp.name);self.store.init()
  self.users={x:{'token':x*40,'role':'user','grants':['register','publish','invoke']} for x in ('alice','bob')}
  self.store.seed_users(self.users);self.p=Products(self.store)
  self.payload={'name':'My agent','source_b64':base64.b64encode(b'print(1)').decode(),'sha256':hashlib.sha256(b'print(1)').hexdigest(),'dependency_profile':'stdlib-v1'}
  self.policy={'runtime_kind':'vm','timeout_seconds':180,'memory_operations':[],'mcp_tools':[],'model':False}
 def tearDown(self):self.tmp.cleanup()
 def register(self,key='reg'):return self.p.register('alice',self.payload,key)
 def pub(self):return self.p.publish('alice',self.register()['id'],self.policy,'pub')
 def counts(self):return [self.store.query('SELECT count(*) n FROM '+t)[0]['n'] for t in ['agent_assets','agent_versions','agent_products','agent_workspaces','memory_namespaces','agent_sessions','agent_service_revisions','product_publications','product_receipts']]
 def test_concurrent_registration_publish_replay_and_conflict(self):
  with concurrent.futures.ThreadPoolExecutor(4) as e:r=list(e.map(lambda _:self.register(),range(4)))
  self.assertEqual(len({x['id'] for x in r}),1)
  with concurrent.futures.ThreadPoolExecutor(4) as e:p=list(e.map(lambda _:self.pub(),range(4)))
  self.assertEqual(len({x['id'] for x in p}),1)
  self.assertEqual(self.counts(),[1,1,1,1,0,1,1,1,2])
  with self.assertRaises(Conflict):self.p.register('alice',self.payload|{'name':'changed'},'reg')
  with self.assertRaises(Conflict):self.p.publish('alice',r[0]['id'],self.policy|{'runtime_kind':'microvm'},'pub')
 def test_invalid_source_and_publish_roll_back_every_child(self):
  with self.assertRaises(ValueError):self.p.register('alice',self.payload|{'sha256':'0'*64},'bad')
  self.assertEqual(self.counts(),[0]*9)
  a=self.register();before=self.counts()
  for policy in [self.policy|{'runtime_kind':'container'},self.policy|{'model':True,'memory_operations':['get','put']},self.policy|{'mcp_tools':['fake']}]:
   with self.assertRaises((ValueError,Missing)):self.p.publish('alice',a['id'],policy,'bad-pub')
   self.assertEqual(self.counts(),before)
 def test_ownership_membership_does_not_grant_acting_authority(self):
  a=self.register();p=self.pub()
  self.assertEqual(self.p.list('bob'),[]);self.assertEqual(self.p.publications('bob'),[])
  with self.assertRaises(Missing):self.p.get('bob',p['id'])
  with self.assertRaises(Missing):self.p.publish('bob',a['id'],self.policy,'foreign')
  for grant in ['register','publish','invoke']:
   with self.store.tx() as c:c.execute('DELETE FROM owner_grants WHERE owner=? AND permission=?',('alice',grant))
   with self.assertRaises(Denied):
    if grant=='register':self.register()
    elif grant=='publish':self.pub()
    else:self.p.submit('alice',p['id'],{'expected_workspace_revision':0,'input':{}},'run')
 def test_distinct_publications_and_scoped_execution_replay(self):
  p=self.pub();q=self.p.publish('alice',p['product_id'],self.policy|{'memory_operations':['get','put'],'mcp_tools':['runtime_info']},'pub2')
  self.assertNotEqual(p['workspace_id'],q['workspace_id']);self.assertNotEqual(p['session_id'],q['session_id'])
  payload={'expected_workspace_revision':0,'input':{'question':'hello'}}
  e=self.p.submit('alice',p['id'],payload,'same');f=self.p.submit('alice',q['id'],payload,'same')
  self.assertNotEqual(e,f);self.assertEqual(self.p.submit('alice',p['id'],payload,'same'),e)
  with self.assertRaises(Conflict):self.p.submit('alice',p['id'],payload|{'input':{'other':1}},'same')
  self.p.checked('alice',p['id'],e)
  with self.assertRaises(Missing):self.p.checked('alice',q['id'],e)
  self.assertEqual(len(self.p.get('alice',p['id'])['executions']),1)
 def test_registration_and_publication_quota_idempotency_at_limit(self):
  for i in range(4):self.register(str(i))
  with self.assertRaises(Quota):self.register('overflow')
  first=self.register('0')
  for i in range(8):self.p.publish('alice',first['id'],self.policy,str(i))
  before=self.counts()
  with self.assertRaises(Quota):self.p.publish('alice',first['id'],self.policy,'overflow')
  self.assertEqual(self.counts(),before)
  self.assertEqual(self.p.publish('alice',first['id'],self.policy,'0')['product_id'],first['id'])
 def test_entitlements_are_explicit_and_revocable(self):
  self.users['alice']['grants'].append('model:deepseek-anthropic-v1');self.store.seed_users(self.users)
  p=self.p.publish('alice',self.register()['id'],self.policy|{'model':True},'model')
  self.assertTrue(p['policy']['model'])
  self.users['alice']['grants'].remove('model:deepseek-anthropic-v1');self.store.seed_users(self.users)
  before=self.counts()
  with self.assertRaises(Missing):self.p.publish('alice',p['product_id'],self.policy|{'model':True},'revoked')
  self.assertEqual(self.counts(),before)

if __name__=='__main__':unittest.main()
