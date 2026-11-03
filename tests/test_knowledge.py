import json,os,sqlite3,unittest
from pathlib import Path
from unittest.mock import patch
from provider.knowledge import Knowledge,ledger
from provider.db import Conflict
from provider.agent_domain import Missing
from provider.memory_forget import ForgetLedger,LedgerUnavailable
from provider.products import Denied
from tests import test_drafts as fixtures
from tests import test_harness_bindings as hf


class KnowledgeTests(unittest.TestCase):
    tearDown=fixtures.DraftTests.tearDown
    def setUp(self):
        fixtures.DraftTests.setUp(self)
        folder=Path(self.tmp.name)/'knowledge-ledger';ForgetLedger.initialize(folder)
        p=patch.dict(os.environ,{'PROVIDER_KNOWLEDGE_LEDGER':str(folder)});p.start();self.addCleanup(p.stop)
        self.knowledge=Knowledge(self.store)
    def payload(self):return {'title':'差旅报销规则','text':'酒店住宿上限为每晚500元，必须保留发票。\n\n餐费上限为每天100元。'}
    def create(self):return self.knowledge.create('alice',self.payload(),'create')
    def test_versions_are_immutable_and_search_has_exact_citations(self):
        d=self.create();new=self.knowledge.update('alice',d['id'],0,self.payload()|{'text':'新规定：上限800元。'},'update')
        with self.store.tx() as con:
            refs=self.knowledge.freeze(con,'alice',[d['version_id']])
            found=self.knowledge.search(con,'alice',refs,'酒店住宿上限')
            self.assertEqual(found['matches'][0]['version_id'],d['version_id'])
            self.assertIn('500元',found['matches'][0]['excerpt']);self.assertEqual(found['matches'][0]['paragraph'],1)
            self.assertEqual(self.knowledge.search(con,'alice',refs,'astronomy')['matches'],[])
        self.assertIn('800元',self.knowledge.read('alice',new['version_id'])['text'])
        self.assertNotIn('text',json.dumps(self.knowledge.get('alice',d['id'])))
    def test_owner_permission_and_integrity_fail_closed(self):
        d=self.create()
        with self.assertRaises(Missing):self.knowledge.read('bob',d['version_id'])
        with self.store.tx() as con:con.execute("UPDATE knowledge_versions SET body='tampered' WHERE id=?",(d['version_id'],))
        with self.assertRaises(Conflict):self.knowledge.read('alice',d['version_id'])
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='register'")
        with self.assertRaises(Denied):self.create()
    def test_delete_purges_all_versions_and_restored_backup_is_not_resurrected(self):
        d=self.create();self.knowledge.update('alice',d['id'],0,self.payload()|{'text':'第二个版本'},'update')
        backup=Path(self.tmp.name)/'before-delete.sqlite3'
        with sqlite3.connect(self.store.path) as source,sqlite3.connect(backup) as target:source.backup(target)
        self.knowledge.delete('alice',d['id'],1,'delete')
        self.assertTrue(all(r['body'] is None for r in self.store.query('SELECT body FROM knowledge_versions')))
        with sqlite3.connect(backup) as source,sqlite3.connect(self.store.path) as target:source.backup(target)
        with self.assertRaises(Conflict):self.knowledge.read('alice',d['version_id'])
        self.assertEqual(self.knowledge.get('alice',d['id'])['state'],'DELETED')
        self.assertTrue(all(r['body'] is None for r in self.store.query('SELECT body FROM knowledge_versions')))
    def test_ledger_failure_and_stale_revision_cannot_delete(self):
        d=self.create()
        with self.assertRaises(Conflict):self.knowledge.delete('alice',d['id'],1,'stale')
        (ledger().path/'head.json').write_text('broken')
        with self.assertRaises(LedgerUnavailable):self.knowledge.delete('alice',d['id'],0,'broken')
        self.assertEqual(self.store.query('SELECT state FROM knowledge_documents')[0]['state'],'ACTIVE')
    def test_invalid_input_and_replayed_receipt_do_not_restore_text(self):
        for payload in [self.payload()|{'url':'https://bad.test'},self.payload()|{'text':'中'*6000},self.payload()|{'title':' '},self.payload()|{'text':'\0'}]:
            with self.assertRaises(ValueError):self.knowledge.create('alice',payload,'invalid')
        d=self.create();self.knowledge.delete('alice',d['id'],0,'delete')
        self.assertEqual(self.create(),d)
        with self.assertRaises(Conflict):self.knowledge.read('alice',d['version_id'])
        receipts=json.dumps(self.store.query("SELECT response_json FROM product_receipts WHERE operation LIKE 'knowledge%'") )
        self.assertNotIn('酒店住宿上限',receipts)


class KnowledgeBindingTests(unittest.TestCase):
    tearDown=hf.HarnessBindingTests.tearDown
    infra_action=hf.HarnessBindingTests.infra_action
    selection=hf.HarnessBindingTests.selection
    def setUp(self):
        hf.HarnessBindingTests.setUp(self)
        folder=Path(self.tmp.name)/'knowledge-ledger';ForgetLedger.initialize(folder)
        p=patch.dict(os.environ,{'PROVIDER_KNOWLEDGE_LEDGER':str(folder)});p.start();self.addCleanup(p.stop)
        from provider.harness_contract import CAPABILITIES
        p=patch.dict(CAPABILITIES,{'knowledge':CAPABILITIES['knowledge']|{'state':'implemented'}});p.start();self.addCleanup(p.stop)
        self.store.seed_users({'alice':{'role':'user','token':'a'*40,'grants':['register','publish','invoke','workspace_write','capability:knowledge']}})
    def test_bound_mailbox_search_and_replay_reauthorize_after_delete(self):
        from provider.harness_contract import catalog
        from provider.knowledge_calls import KnowledgeCalls
        knowledge=Knowledge(self.store);doc=knowledge.create('alice',{'title':'Hotel policy','text':'Hotel nightly limit is 500 CNY.'},'document')
        selection=self.selection();selection['knowledge_version_ids']=[doc['version_id']]
        selection['declaration']['capabilities'].append({'capability_id':'knowledge','implementation_id':catalog()['capabilities']['knowledge']['implementation_id'],'operations':['search']})
        pub=self.domain.publish('alice',self.product['id'],self.policy,'','bound',harness=selection)
        conv=self.domain.create('alice',pub['id'],'conv');turn=self.domain.submit('alice',conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'Hotel'}},'turn')
        execution,lease=self.store.admit();self.store.set_lease(lease['id'],'READY');self.store.transition(execution['id'],'RUNNING')
        calls=KnowledgeCalls(self.store);request={'seq':1,'op':'knowledge.search','query':'Hotel'}
        response=calls.call(execution['id'],lease['id'],request);self.assertTrue(response['ok']);self.assertIn('500',response['result']['matches'][0]['excerpt'])
        self.assertEqual(response,calls.call(execution['id'],lease['id'],request))
        self.assertNotIn('Hotel nightly limit',self.store.query("SELECT response_json FROM external_calls WHERE kind='knowledge'")[0]['response_json'])
        knowledge.delete('alice',doc['id'],0,'delete')
        with self.assertRaises(Conflict):calls.call(execution['id'],lease['id'],request)
        with self.assertRaises(Conflict):self.domain.create('alice',pub['id'],'new')
        self.assertEqual(turn['execution_id'],execution['id'])
