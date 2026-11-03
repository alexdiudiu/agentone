import json
import unittest
from provider.db import Conflict
from provider.drafts import Drafts
from provider.skills import Skills
from provider.agent_domain import Missing
from tests import test_harness_bindings as fixtures


class SkillBindings(unittest.TestCase):
    setUp=fixtures.HarnessBindingTests.setUp
    tearDown=fixtures.HarnessBindingTests.tearDown
    infra_action=fixtures.HarnessBindingTests.infra_action
    selection=fixtures.HarnessBindingTests.selection

    def skill(self):
        self.skills=Skills(self.store)
        self.definition=self.skills.create('alice',{'name':'expense-review','description':'Review expenses','instructions':'Always cite policy R42.'},'skill')
        return self.skills.publish('alice',self.definition['id'],0,'v1')

    def body(self,version):
        return {'name':'Skilled Agent','mode':'configured','source_b64':'','dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'Be precise.',
                'policy':self.policy|{'model':True},'harness':self.selection(model=True,standard=True)|{'skill_version_ids':[version['id']]}}

    def release(self):
        self.version=self.skill();self.drafts=Drafts(self.store)
        self.draft=self.drafts.create('alice',self.body(self.version),'draft')
        return self.drafts.release('alice',self.draft['id'],0,'publish','release')['publication']

    def test_fixed_system_used_in_prepared_guest_context_without_tool_escalation(self):
        pub=self.release();self.assertIn('Always cite policy R42.',pub['snapshot']['system'])
        self.assertEqual(pub['harness']['skills'][0]['id'],self.version['id'])
        self.assertNotIn('instructions',pub['harness']['skills'][0])
        conv=self.domain.create('alice',pub['id'],'conv')
        self.domain.submit('alice',conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'Review'}},'turn')
        execution,lease=self.store.admit();self.store.set_lease(lease['id'],'READY');self.store.transition(execution['id'],'RUNNING')
        _,context,_=self.domain.prepare(execution)
        self.assertEqual(context['snapshot']['system'],pub['snapshot']['system'])
        self.assertNotIn('code_execute',context['harness']['allowed_tools'])

    def test_update_and_archive_leave_fixed_publication_usable(self):
        pub=self.release()
        self.skills.update('alice',self.definition['id'],0,{'name':'expense-review','description':'Next','instructions':'Different rules'},'update')
        self.skills.archive('alice',self.definition['id'],1,'archive')
        self.assertEqual(next(p for p in self.domain.publications('alice') if p['id']==pub['id'])['snapshot']['system'],pub['snapshot']['system'])
        self.domain.create('alice',pub['id'],'new')
        with self.assertRaises(Conflict):self.drafts.release('alice',self.draft['id'],0,'publish','new-release')

    def test_revoke_blocks_new_conversation_and_queued_admission_but_history_readable(self):
        pub=self.release();conv=self.domain.create('alice',pub['id'],'conv')
        turn=self.domain.submit('alice',conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'Review'}},'turn')
        self.skills.revoke('alice',self.version['id'],'revoke')
        with self.assertRaises(Conflict):self.domain.create('alice',pub['id'],'new')
        self.assertIsNone(self.store.admit())
        self.assertEqual(self.store.query('SELECT state FROM infra_executions WHERE id=?',(turn['execution_id'],))[0]['state'],'FAILED')
        self.assertIn('Always cite',next(p for p in self.domain.publications('alice') if p['id']==pub['id'])['snapshot']['system'])

    def test_invalid_duplicates_foreign_and_byo_are_rejected(self):
        version=self.skill();drafts=Drafts(self.store)
        for ids in ([version['id'],version['id']],['skillver-missing']):
            body=self.body(version);body['harness']['skill_version_ids']=ids
            if len(ids)>1:
                with self.assertRaises(ValueError):drafts.create('alice',body,'invalid')
            else:
                d=drafts.create('alice',body,'missing')
                with self.assertRaises(Missing):drafts.release('alice',d['id'],0,'publish','missing')
        with self.store.tx() as con:
            con.execute("UPDATE skill_versions SET owner='bob' WHERE id=?",(version['id'],))
        d=drafts.create('alice',self.body(version),'foreign')
        with self.assertRaises(Missing):drafts.release('alice',d['id'],0,'publish','foreign')

    def test_oversized_combined_prompt_rolls_back_materialization(self):
        version=self.skill();body=self.body(version);body['system']='x'*4096
        drafts=Drafts(self.store);d=drafts.create('alice',body,'large')
        before=len(self.store.query('SELECT * FROM conversation_publications'))
        with self.assertRaises(ValueError):drafts.release('alice',d['id'],0,'publish','large')
        self.assertEqual(len(self.store.query('SELECT * FROM conversation_publications')),before)
        self.assertIsNone(drafts.get('alice',d['id'])['product_id'])
