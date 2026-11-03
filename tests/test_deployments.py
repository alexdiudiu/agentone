import concurrent.futures
import importlib
import json
import os
import sqlite3
import sys
import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from provider.agent_domain import Missing
from provider.db import Conflict
from provider.deployments import Deployments
from provider.products import Denied
from tests import test_conversations_core as fixtures


class DeploymentTests(unittest.TestCase):
    setUp=fixtures.ConversationsCore.setUp
    tearDown=fixtures.ConversationsCore.tearDown
    collect=fixtures.ConversationsCore.collect
    success=fixtures.ConversationsCore.success
    def deploy(self,key='deployment'):
        return Deployments(self.store).create('alice','Research service',self.pub['id'],key)
    def payload(self,conversation_id,text='hello'):
        view=self.domain.get('alice',conversation_id)
        return {'expected_version':view['version'],'expected_workspace_revision':0,'input':{'text':text}}
    def test_endpoint_switch_and_rollback_keep_old_sessions_fixed(self):
        domain=Deployments(self.store);d=self.deploy();old=domain.create_conversation('alice',d['id'],'old')
        newpub=self.domain.publish('alice',self.product['id'],self.policy,'New instruction','newpub')
        switched=domain.switch('alice',d['id'],0,newpub['id'],'switch')
        new=domain.create_conversation('alice',d['id'],'new')
        self.assertEqual(switched['endpoint_path'],d['endpoint_path'])
        self.assertEqual(domain.conversation('alice',d['id'],old['conversation_id'])['publication']['snapshot']['system'],'Original instructions')
        self.assertEqual(domain.conversation('alice',d['id'],new['conversation_id'])['publication']['snapshot']['system'],'New instruction')
        turn=domain.submit('alice',d['id'],old['conversation_id'],self.payload(old['conversation_id']),'old-turn')
        self.assertEqual(turn['generation'],1);self.assertEqual(turn['publication_id'],self.pub['id'])
        self.success(turn)
        result=domain.conversation('alice',d['id'],old['conversation_id'])
        self.assertEqual(result['turns'][0]['state'],'SUCCEEDED')
        self.assertEqual(result['messages'][-1]['content']['result']['total'],450)
        back=domain.switch('alice',d['id'],1,self.pub['id'],'rollback')
        rolled=domain.create_conversation('alice',d['id'],'rolled')
        self.assertEqual(back['generation'],3);self.assertEqual(rolled['publication_id'],self.pub['id'])
        self.assertEqual(domain.conversation('alice',d['id'],new['conversation_id'])['generation'],2)
        self.assertEqual(len(domain.history('alice',d['id'])),3)
    def test_creation_does_not_submit_and_128_character_retries_do_not_duplicate(self):
        domain=Deployments(self.store);d=self.deploy();key='a'*128
        c=domain.create_conversation('alice',d['id'],key)
        self.assertEqual(c,domain.create_conversation('alice',d['id'],key))
        self.assertEqual(self.store.query('SELECT * FROM infra_executions'),[])
        payload=self.payload(c['conversation_id'])
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:domain.submit('alice',d['id'],c['conversation_id'],payload,key),range(2)))
        self.assertEqual(results[0],results[1]);self.assertEqual(len(self.store.query('SELECT * FROM infra_executions')),1)
        with self.assertRaises(Conflict):domain.submit('alice',d['id'],c['conversation_id'],payload|{'input':{'text':'changed'}},key)
    def test_disable_blocks_new_work_but_preserves_accepted_receipt_and_reads(self):
        domain=Deployments(self.store);d=self.deploy();c=domain.create_conversation('alice',d['id'],'session');cid=c['conversation_id']
        payload=self.payload(cid);turn=domain.submit('alice',d['id'],cid,payload,'turn')
        domain.status('alice',d['id'],0,False,'disable')
        self.assertEqual(turn,domain.submit('alice',d['id'],cid,payload,'turn'))
        with self.assertRaises(Conflict):domain.create_conversation('alice',d['id'],'new')
        with self.assertRaises(Conflict):domain.submit('alice',d['id'],cid,payload,'other')
        self.assertEqual(domain.conversation('alice',d['id'],cid)['generation'],1)
        domain.status('alice',d['id'],1,True,'enable')
        self.assertEqual(domain.get('alice',d['id'])['state'],'ENABLED')
    def test_foreign_owner_admin_and_arbitrary_or_cross_endpoint_sessions_rejected(self):
        with self.store.tx() as con:con.execute("INSERT INTO owner_grants VALUES('bob','platform:manage')")
        domain=Deployments(self.store);a=self.deploy();b=self.deploy('second');c=domain.create_conversation('alice',a['id'],'session');cid=c['conversation_id']
        for action in [lambda:domain.get('bob',a['id']),lambda:domain.create_conversation('bob',a['id'],'foreign'),lambda:domain.conversation('alice',b['id'],cid),lambda:domain.submit('alice',b['id'],cid,self.payload(cid),'foreign'),lambda:domain.conversation('alice',a['id'],self.conv['id'])]:
            with self.assertRaises(Missing):action()
        self.assertEqual(domain.listing('bob'),[])
    def test_author_and_caller_permissions_remain_separate_on_replay(self):
        domain=Deployments(self.store);d=self.deploy()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='publish'")
        c=domain.create_conversation('alice',d['id'],'caller')
        with self.assertRaises(Denied):self.deploy()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='invoke'")
        with self.assertRaises(Denied):domain.create_conversation('alice',d['id'],'caller')
        with self.assertRaises(Denied):domain.conversation('alice',d['id'],c['conversation_id'])
    def test_old_publication_offline_blocks_old_session_after_switch(self):
        domain=Deployments(self.store);d=self.deploy();c=domain.create_conversation('alice',d['id'],'session')
        new=self.domain.publish('alice',self.product['id'],self.policy,'new','new')
        domain.switch('alice',d['id'],0,new['id'],'switch')
        self.domain.set_online('alice',self.pub['id'],0,False)
        with self.assertRaises(Conflict):domain.submit('alice',d['id'],c['conversation_id'],self.payload(c['conversation_id']),'blocked')
        self.assertEqual(domain.create_conversation('alice',d['id'],'new')['publication_id'],new['id'])
    def test_endpoint_message_cursor_can_read_later_turns(self):
        domain=Deployments(self.store);d=self.deploy();c=domain.create_conversation('alice',d['id'],'session');cid=c['conversation_id']
        first=domain.submit('alice',d['id'],cid,self.payload(cid),'first');self.success(first)
        before=domain.conversation('alice',d['id'],cid);cursor=before['next_cursor']
        second=domain.submit('alice',d['id'],cid,self.payload(cid,'second'),'second');self.success(second,total=900)
        later=domain.conversation('alice',d['id'],cid,after_seq=cursor)
        self.assertEqual(len(later['messages']),2)
        self.assertEqual(later['messages'][-1]['content']['result']['total'],900)
    def test_agent_offline_blocks_endpoint_and_new_deployment(self):
        from provider.lifecycle import Lifecycle
        domain=Deployments(self.store);d=self.deploy()
        Lifecycle(self.store).availability('alice',self.product['id'],False,0,'offline')
        with self.assertRaises(Conflict):domain.create_conversation('alice',d['id'],'blocked')
        with self.assertRaises(Conflict):self.deploy('new')
    def test_debug_and_different_agent_targets_are_rejected(self):
        from provider.drafts import Drafts
        from tests import test_drafts
        domain=Deployments(self.store);d=self.deploy()
        draft=Drafts(self.store).create('alice',test_drafts.DraftTests.body(self),'draft')
        debug=Drafts(self.store).release('alice',draft['id'],0,'debug','debug')['publication']
        with self.assertRaises(Conflict):domain.create('alice','Debug',debug['id'],'debug')
        other=self.domain.register('alice',self.registration|{'name':'Other'},'other-agent')
        otherpub=self.domain.publish('alice',other['id'],self.policy,'other','other-pub')
        with self.assertRaises(Conflict):domain.switch('alice',d['id'],0,otherpub['id'],'other-target')
    def test_cas_bool_rejected_and_conflicting_key_no_extra_generation(self):
        domain=Deployments(self.store);d=self.deploy();new=self.domain.publish('alice',self.product['id'],self.policy,'new','new')
        with self.assertRaises(ValueError):domain.status('alice',d['id'],True,False,'bool')
        domain.switch('alice',d['id'],0,new['id'],'switch')
        with self.assertRaises(Conflict):domain.status('alice',d['id'],0,False,'stale')
        with self.assertRaises(Conflict):domain.switch('alice',d['id'],1,self.pub['id'],'switch')
        self.assertEqual(len(domain.history('alice',d['id'])),2)
    def test_content_tamper_blocks_read_create_and_old_session_calls(self):
        domain=Deployments(self.store);d=self.deploy();c=domain.create_conversation('alice',d['id'],'session')
        with self.store.tx() as con:con.execute("UPDATE conversation_publications SET snapshot_json=? WHERE id=?",(json.dumps(self.pub['snapshot']|{'system':'tampered'}),self.pub['id']))
        for action in [lambda:domain.get('alice',d['id']),lambda:domain.create_conversation('alice',d['id'],'new'),lambda:domain.conversation('alice',d['id'],c['conversation_id'])]:
            with self.assertRaises(Conflict):action()
    def test_origin_failure_rolls_back_conversation_and_workspace(self):
        domain=Deployments(self.store);d=self.deploy()
        before={t:self.store.query('SELECT count(*) n FROM '+t)[0]['n'] for t in ['conversations','agent_workspaces','product_receipts']}
        with self.store.tx() as con:con.execute("CREATE TRIGGER stop_origin BEFORE INSERT ON deployment_conversations BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(sqlite3.IntegrityError):domain.create_conversation('alice',d['id'],'failed')
        self.assertEqual(before,{t:self.store.query('SELECT count(*) n FROM '+t)[0]['n'] for t in before})
    def test_turn_receipt_failure_rolls_back_admission_and_input_message(self):
        domain=Deployments(self.store);d=self.deploy();c=domain.create_conversation('alice',d['id'],'session')
        with self.store.tx() as con:con.execute("CREATE TRIGGER stop_receipt BEFORE INSERT ON product_receipts WHEN NEW.operation LIKE 'endpoint-turn:%' BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(sqlite3.IntegrityError):domain.submit('alice',d['id'],c['conversation_id'],self.payload(c['conversation_id']),'failed')
        for table in ['infra_executions','conversation_turns','conversation_messages']:
            self.assertEqual(self.store.query('SELECT * FROM '+table),[])
    def test_schema19_upgrade_is_repeatable_and_preserves_existing_rows(self):
        with self.store.tx() as con:
            for table in ['deployment_conversations','deployment_generations','deployments']:con.execute('DROP TABLE '+table)
            con.execute('DELETE FROM schema_version WHERE version=20')
            tables=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            before={t:[tuple(r) for r in con.execute('SELECT * FROM '+t)] for t in tables}
        self.store.init();self.store.init()
        with self.store.tx() as con:
            self.assertEqual(before,{t:[tuple(r) for r in con.execute('SELECT * FROM '+t)] for t in tables})
            self.assertEqual(con.execute('SELECT max(version) FROM schema_version').fetchone()[0],22)


class DeploymentHTTP(unittest.TestCase):
    def setUp(self):
        self.f=DeploymentTests();self.f.setUp();self.was_loaded='provider.api' in sys.modules
        with patch.dict(os.environ,{'PROVIDER_DATA':self.f.tmp.name}):self.api=importlib.import_module('provider.api')
        self.patch=patch.object(self.api,'store',self.f.store);self.patch.start()
        from provider.deployments_api import make_router
        app=FastAPI();app.include_router(make_router(self.f.store,self.api.user));self.client=TestClient(app)
        self.headers={'Authorization':'Bearer '+self.f.users['alice']['token'],'Idempotency-Key':'request'}
    def tearDown(self):
        self.client.close();self.patch.stop();self.f.tearDown()
        if not self.was_loaded:sys.modules.pop('provider.api',None)
    def test_authenticated_endpoint_accepts_and_reads_turn_and_forbids_foreign(self):
        response=self.client.post('/agentone/v4/deployments',json={'name':'Service','publication_id':self.f.pub['id']},headers=self.headers)
        self.assertEqual(response.status_code,201,response.text);endpoint=response.json()['endpoint_path']
        created=self.client.post(endpoint+'/conversations',json={},headers=self.headers)
        self.assertEqual(created.status_code,201,created.text);cid=created.json()['conversation_id']
        turn=self.client.post(endpoint+'/conversations/'+cid+'/turns',json=self.f.payload(cid),headers=self.headers)
        self.assertEqual(turn.status_code,202,turn.text)
        self.f.success(turn.json())
        result=self.client.get(endpoint+'/conversations/'+cid,headers=self.headers)
        self.assertEqual(result.status_code,200,result.text);self.assertEqual(result.json()['turns'][0]['state'],'SUCCEEDED')
        self.assertEqual(self.client.get(endpoint+'/conversations/'+cid,headers={'Authorization':'Bearer '+self.f.users['bob']['token']}).status_code,404)
        self.assertEqual(self.client.post(endpoint+'/conversations',json={}).status_code,401)
    def test_unknown_fields_and_boolean_revisions_do_not_mutate(self):
        root='/agentone/v4/deployments'
        body={'name':'Service','publication_id':self.f.pub['id']}
        self.assertEqual(self.client.post(root,json=body|{'owner':'bob'},headers=self.headers).status_code,422)
        d=self.client.post(root,json=body,headers=self.headers).json()
        self.assertEqual(self.client.post(root+'/'+d['id']+'/status',json={'expected_revision':True,'enabled':False},headers=self.headers).status_code,422)
        endpoint=d['endpoint_path'];c=self.client.post(endpoint+'/conversations',json={},headers=self.headers).json()
        self.assertEqual(self.client.post(endpoint+'/conversations/'+c['conversation_id']+'/turns',json=self.f.payload(c['conversation_id'])|{'runtime_kind':'container'},headers=self.headers).status_code,422)
        self.assertEqual(self.f.store.query('SELECT * FROM infra_executions'),[])
