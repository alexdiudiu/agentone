import base64,copy,unittest
from provider.drafts import Drafts
from provider.db import Conflict
from provider.agent_domain import Missing
from tests import test_conversations_core as core

class DraftTests(unittest.TestCase):
 setUp=core.ConversationsCore.setUp
 tearDown=core.ConversationsCore.tearDown
 def body(self,mode='byo'):
  return {'name':'Draft Agent','mode':mode,'source_b64':self.registration['source_b64'] if mode=='byo' else '', 'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'First instruction','policy':self.policy|{'model':mode=='configured'}}
 def test_draft_revision_replay_and_owner(self):
  d=Drafts(self.store);body=self.body();draft=d.create('alice',body,'new')
  self.assertEqual(d.create('alice',body,'new'),draft)
  with self.assertRaises(Missing):d.get('bob',draft['id'])
  d.update('alice',draft['id'],0,body|{'system':'Changed'},'update')
  with self.assertRaises(Conflict):d.update('alice',draft['id'],0,body,'stale')
  self.assertEqual(d.get('alice',draft['id'])['body']['system'],'Changed')
 def test_old_publication_and_context_immutable(self):
  d=Drafts(self.store);draft=d.create('alice',self.body(),'new');ref=draft['id']
  old=d.release('alice',ref,0,'publish','old');pub=old['publication'];conv=self.domain.create('alice',pub['id'],'old')
  d.update('alice',ref,0,self.body()|{'system':'Second instruction'},'update')
  new=d.release('alice',ref,1,'publish','new')
  self.assertEqual(self.domain.get('alice',conv['id'])['publication']['snapshot']['system'],'First instruction')
  self.assertEqual(new['publication']['snapshot']['system'],'Second instruction')
  self.assertNotEqual(new['publication']['id'],pub['id'])
  self.assertEqual(new['publication']['snapshot']['agent_version'],pub['snapshot']['agent_version'])
  self.assertEqual(new['publication']['product_id'],pub['product_id'])
  self.assertEqual(d.get('alice',ref)['default_publication_id'],new['publication']['id'])
 def test_debug_data_is_separate_and_does_not_change_default(self):
  d=Drafts(self.store);ref=d.create('alice',self.body(),'new')['id'];pub=d.release('alice',ref,0,'publish','p')
  debug=d.release('alice',ref,0,'debug','d');self.assertEqual(d.release('alice',ref,0,'debug','d'),debug)
  live=self.domain.create('alice',pub['publication']['id'],'live')
  self.assertNotEqual(debug['conversation']['workspace_id'],live['workspace_id'])
  self.assertEqual(d.get('alice',ref)['default_publication_id'],pub['publication']['id'])
  self.assertEqual(len(d.get('alice',ref)['releases']),2)
 def test_configured_is_fixed_guest_source_and_explicit_model(self):
  self.users['alice']['grants'].append('model:deepseek-anthropic-v1');self.store.seed_users(self.users)
  d=Drafts(self.store);ref=d.create('alice',self.body('configured'),'new')['id'];result=d.release('alice',ref,0,'debug','d')
  self.assertEqual(result['publication']['snapshot']['loop'],'standard')
  version=self.store.query('SELECT source_b64 FROM agent_versions WHERE id=?',(result['publication']['version_id'],))[0]
  self.assertIn(b'Platform standard loop',base64.b64decode(version['source_b64']))
  self.assertTrue(result['publication']['policy']['model'])
 def test_code_loop_remains_byo_and_no_guest_code_runs_on_save(self):
  d=Drafts(self.store);body=self.body();body['source_b64']=base64.b64encode(b'raise RuntimeError("must never execute on host")').decode()
  ref=d.create('alice',body,'new')['id'];result=d.release('alice',ref,0,'publish','p')
  self.assertEqual(result['publication']['snapshot']['loop'],'byo');self.assertFalse(self.store.query('SELECT * FROM infra_executions'))
 def test_default_switch_and_prepare_reuses_exact_code_version(self):
  d=Drafts(self.store);ref=d.create('alice',self.body(),'new')['id']
  prepared=d.prepare('alice',ref,0,'check');one=d.release('alice',ref,0,'publish','one');two=d.release('alice',ref,0,'publish','two')
  self.assertEqual(prepared['version_id'],one['publication']['version_id'])
  self.assertEqual(one['publication']['version_id'],two['publication']['version_id'])
  d.default('alice',ref,0,one['publication']['id'],'default')
  self.assertEqual(d.get('alice',ref)['default_publication_id'],one['publication']['id'])
  with self.assertRaises(Conflict):d.default('alice',ref,0,two['publication']['id'],'stale')
 def test_failed_release_rolls_back_materialization(self):
  d=Drafts(self.store);ref=d.create('alice',self.body()|{'policy':self.policy|{'model':True}},'new')['id']
  before=len(self.store.query('SELECT * FROM agent_versions'))
  from provider.products import Denied
  with self.assertRaises(Denied):d.release('alice',ref,0,'publish','p')
  self.assertIsNone(d.get('alice',ref)['product_id']);self.assertEqual(len(self.store.query('SELECT * FROM agent_versions')),before)

if __name__=='__main__':unittest.main()
