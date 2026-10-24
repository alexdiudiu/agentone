import base64,json,unittest
from unittest.mock import patch
from provider.lifecycle import Lifecycle
from provider.drafts import Drafts
from provider.agent_domain import AgentDomain,Missing
from provider.db import Conflict
from tests import test_conversations_core as core

class LifecycleTests(unittest.TestCase):
 setUp=core.ConversationsCore.setUp
 tearDown=core.ConversationsCore.tearDown
 submit=core.ConversationsCore.submit
 collect=core.ConversationsCore.collect
 success=core.ConversationsCore.success
 def test_offline_stop_and_archive_gates(self):
  life=Lifecycle(self.store);turn=self.submit()
  with self.assertRaises(Conflict):life.publication('alice',self.pub['id'],'archive',0,'a')
  stopped=life.publication('alice',self.pub['id'],'stop',0,'stop');self.assertEqual(stopped['state'],'OFFLINE')
  self.assertEqual(self.store.query('SELECT state FROM infra_executions')[0]['state'],'CANCELED')
  archive=life.publication('alice',self.pub['id'],'archive',1,'archive');self.assertEqual(archive['state'],'ARCHIVED')
  with self.assertRaises(Conflict):self.domain.set_online('alice',self.pub['id'],2,True)
 def test_close_blocks_new_turn_and_cleanup_is_scoped(self):
  life=Lifecycle(self.store);other=self.domain.create('alice',self.pub['id'],'other')
  self.success(self.submit(),450,{'report.md':b'private report'})
  ws=AgentDomain(self.store).get_workspace('alice',other['workspace_id']);AgentDomain(self.store).update_workspace('alice',other['workspace_id'],ws['revision'],{'keep.txt':base64.b64encode(b'other').decode()})
  with self.store.tx() as c:c.execute('INSERT INTO memory_documents VALUES(?,?,?)',(self.conv['memory_id'],'private','{"secret":1}'))
  view=self.domain.get('alice',self.conv['id']);life.close('alice',self.conv['id'],view['version'],'close')
  with self.assertRaises(Missing):self.submit('closed')
  result=life.cleanup('alice',self.conv['id'],'clean');self.assertEqual(result['state'],'DONE')
  self.assertFalse(self.store.query('SELECT * FROM conversation_results'));self.assertFalse(self.store.query('SELECT * FROM artifacts'))
  self.assertFalse(self.store.query('SELECT * FROM memory_documents WHERE namespace_id=?',(self.conv['memory_id'],)))
  self.assertEqual(AgentDomain(self.store).get_workspace('alice',other['workspace_id'])['files']['keep.txt'],base64.b64encode(b'other').decode())
  self.assertEqual(life.cleanup('alice',self.conv['id'],'clean')['state'],'DONE')
 def test_cleanup_failure_is_visible_and_retryable(self):
  life=Lifecycle(self.store);self.success(self.submit(),450,{'report.md':b'private'})
  life.close('alice',self.conv['id'],self.domain.get('alice',self.conv['id'])['version'],'close')
  with patch('pathlib.Path.unlink',side_effect=OSError('injected')):self.assertEqual(life.cleanup('alice',self.conv['id'],'clean')['state'],'FAILED')
  self.assertEqual(life.cleanup('alice',self.conv['id'],'clean')['state'],'DONE')
 def test_unreleased_lease_and_shared_reference_block_cleanup(self):
  life=Lifecycle(self.store);turn=self.submit();execution,lease=self.collect(turn);self.store.transition(execution['id'],'FAILED')
  with self.assertRaises(Conflict):life.close('alice',self.conv['id'],self.domain.get('alice',self.conv['id'])['version'],'close')
  self.store.set_lease(lease['id'],'RELEASED');life.close('alice',self.conv['id'],self.domain.get('alice',self.conv['id'])['version'],'close2')
  AgentDomain(self.store).revision('alice',self.product['version_id'],self.conv['workspace_id'],{'runtime_kind':'vm','required_isolation':'dedicated_kernel','timeout_seconds':180})
  with self.assertRaises(Conflict):life.cleanup('alice',self.conv['id'],'clean')
 def test_direct_agent_delete_mark_and_orphan_artifact_cleanup(self):
  life=Lifecycle(self.store);self.success(self.submit(),450)
  eid=self.store.query('SELECT id FROM infra_executions')[0]['id'];orphan=self.store.root/'artifacts'/eid/'orphan.json';orphan.write_text('private orphan')
  life.close('alice',self.conv['id'],self.domain.get('alice',self.conv['id'])['version'],'close')
  self.assertEqual(life.cleanup('alice',self.conv['id'],'cleanup')['state'],'DONE');self.assertFalse(orphan.exists())
  with self.assertRaises(Conflict):life.product('alice',self.product['id'],'delete','delete')
  self.domain.set_online('alice',self.pub['id'],0,False);life.product('alice',self.product['id'],'delete','delete2')
  self.assertEqual(self.domain.products('alice'),[])
  with self.assertRaises(Conflict):self.domain.set_online('alice',self.pub['id'],1,True)
 def test_foreign_operations_and_agent_tombstone(self):
  life=Lifecycle(self.store)
  with self.assertRaises(Missing):life.close('bob',self.conv['id'],0,'close')
  with self.assertRaises(Missing):life.cleanup('bob',self.conv['id'],'clean')
  d=Drafts(self.store);ref=d.create('alice',{'name':'BYO','mode':'byo','source_b64':self.registration['source_b64'],'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'','policy':self.policy},'new')['id'];release=d.release('alice',ref,0,'publish','pub')
  with self.assertRaises(Conflict):life.draft('alice',ref,'delete',0,'delete')
  pub=release['publication'];self.domain.set_online('alice',pub['id'],0,False);life.draft('alice',ref,'delete',0,'delete2')
  with self.assertRaises(Conflict):self.domain.set_online('alice',pub['id'],1,True)
  self.assertTrue(self.store.query('SELECT * FROM agent_versions WHERE id=?',(pub['version_id'],)))

if __name__=='__main__':unittest.main()
