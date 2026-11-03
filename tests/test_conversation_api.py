"""Actual v2 ASGI + SQLite + Worker test Adapter; no guest or real model claim."""
import json
import unittest
from fastapi import FastAPI, Header
from fastapi.testclient import TestClient
from provider.conversation_api import make_router
from provider.worker import Worker
from tests import test_conversations_core as core
from tests import test_conversation_execution as execution


class ConversationHTTP(unittest.TestCase):
    def setUp(self):
        core.ConversationsCore.setUp(self)
        def authenticate(x_test_owner: str = Header(default='alice')):
            return {'id':x_test_owner,'role':'admin' if x_test_owner=='bob' else 'user'}
        app=FastAPI();app.include_router(make_router(self.store,authenticate))
        self.client=TestClient(app)
        self.root='/agentone/v2/conversations/'+self.conv['id']
        self.bob={'X-Test-Owner':'bob'}
    def tearDown(self):
        self.client.close();core.ConversationsCore.tearDown(self)
    def post(self,path,payload,key='request'):
        return self.client.post(path,json=payload,headers={'Idempotency-Key':key})
    def turn(self,key='turn',message='hello'):
        view=self.domain.get('alice',self.conv['id'])
        from provider.agent_domain import AgentDomain
        workspace=AgentDomain(self.store).get_workspace('alice',self.conv['workspace_id'])
        payload={'expected_version':view['version'],'expected_workspace_revision':workspace['revision'],'input':{'text':message}}
        return self.post(self.root+'/turns',payload,key),payload
    def test_admin_content_scope_and_lists(self):
        for path in ['/products','/publications','/conversations']:
            self.assertEqual(len(self.client.get('/agentone/v2'+path).json()),1)
            self.assertEqual(self.client.get('/agentone/v2'+path,headers=self.bob).json(),[])
        for path in [self.root,self.root+'/workspace','/agentone/v2/publications/'+self.pub['id']]:
            self.assertEqual(self.client.get(path,headers=self.bob).status_code,404)

    def test_agent_availability_is_strict_owner_scoped_and_versioned(self):
        path='/agentone/v2/products/'+self.product['id']+'/availability'
        body={'online':False,'expected_revision':0}
        self.assertEqual(self.client.post(path,json=body,headers=self.bob|{'Idempotency-Key':'foreign'}).status_code,404)
        self.assertEqual(self.post(path,body|{'online':'false'},'bad').status_code,422)
        self.assertEqual(self.post(path,body,'offline').status_code,200)
        self.assertEqual(self.post(path,body,'offline').status_code,200)
        self.assertEqual(self.post(path,{'online':True,'expected_revision':0},'stale').status_code,409)
        self.assertEqual(self.client.get('/agentone/v2/products').json()[0]['availability']['state'],'OFFLINE')
    def test_registration_contract_and_creation_replay(self):
        data=self.registration|{'name':'HTTP agent','protocol':'agentone-conversation-v2'}
        first=self.post('/agentone/v2/products',data,'register-http');self.assertEqual(first.status_code,201,first.text)
        self.assertEqual(self.post('/agentone/v2/products',data,'register-http').json()['id'],first.json()['id'])
        self.assertEqual(self.post('/agentone/v2/products',data|{'owner':'alice'},'forged').status_code,422)
        self.assertEqual(self.post('/agentone/v2/products',data|{'protocol':'agentone-python-v1'},'wrong-protocol').status_code,422)
        path='/agentone/v2/publications/'+self.pub['id']+'/conversations'
        one=self.post(path,{},'create-http');self.assertEqual(one.status_code,201)
        self.assertEqual(self.post(path,{},'create-http').json()['id'],one.json()['id'])
        self.assertNotEqual(one.json()['workspace_id'],self.conv['workspace_id'])
        self.assertEqual(self.post(path,{'workspace_id':self.conv['workspace_id']},'forged').status_code,422)
        self.assertEqual(self.client.post(path,json={},headers=self.bob|{'Idempotency-Key':'foreign'}).status_code,404)
    def test_turn_idempotency_busy_and_client_history_rejection(self):
        first,payload=self.turn();self.assertEqual(first.status_code,202,first.text)
        again=self.post(self.root+'/turns',payload,'turn');self.assertEqual(again.json()['id'],first.json()['id'])
        self.assertEqual(self.post(self.root+'/turns',payload|{'input':{'text':'different'}},'turn').status_code,409)
        self.assertEqual(self.turn('second')[0].status_code,409)
        self.assertEqual(self.post(self.root+'/turns',payload|{'history':[]},'forged').status_code,422)
        self.assertEqual(self.client.post(self.root+'/turns',json=payload,headers=self.bob|{'Idempotency-Key':'foreign'}).status_code,404)
    def test_queued_cancel_is_idempotent_and_isolated(self):
        first,_=self.turn();tid=first.json()['id'];path=self.root+'/turns/'+tid+'/cancel'
        self.assertEqual(self.client.post(path,json={},headers=self.bob).status_code,404)
        for _ in range(2):
            result=self.client.post(path,json={});self.assertEqual(result.status_code,200);self.assertEqual(result.json()['state'],'CANCELED')
        value=self.client.get(self.root).json();self.assertEqual([m['role'] for m in value['messages']],['user'])
        self.assertEqual(self.client.get(self.root+'/turns/'+tid).json()['leases'],[])
    def test_csv_scoped_bytes_replay_and_busy(self):
        data={'expected_version':0,'expected_workspace_revision':0,'csv_text':'amount\n450\n'}
        first=self.post(self.root+'/csv',data,'csv');self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(self.post(self.root+'/csv',data,'csv').json(),first.json())
        response=self.client.get(self.root+'/files/data.csv');self.assertEqual(response.content,b'amount\n450\n')
        self.assertIn('attachment',response.headers['content-disposition'])
        self.assertEqual(self.client.get(self.root+'/files/data.csv',headers=self.bob).status_code,404)
        self.assertEqual(self.post(self.root+'/csv',data,'stale').status_code,409)
        self.turn()
        self.assertEqual(self.post(self.root+'/csv',data|{'expected_version':1,'expected_workspace_revision':1},'busy').status_code,409)
    def test_success_poll_and_artifact_download_without_private_logs(self):
        first,_=self.turn();adapter=execution.Adapter();Worker(self.store,{'vm':adapter}).tick()
        tid=first.json()['id'];eid=first.json()['execution_id']
        with self.store.tx() as con:
            con.execute("UPDATE runtime_jobs SET log='PRIVATE_HOST_LOG' WHERE execution_id=?",(eid,))
            self.store.event(con,eid,'DIAGNOSTIC','PRIVATE_HOST_PATH')
        value=self.client.get(self.root+'/turns/'+tid)
        self.assertEqual(value.status_code,200);self.assertEqual(value.json()['state'],'SUCCEEDED')
        self.assertNotIn('PRIVATE_HOST',value.text)
        artifact=value.json()['artifacts'][0]
        path=self.root+'/turns/'+tid+'/artifacts/'+artifact['id']
        result=self.client.get(path);self.assertEqual(result.status_code,200)
        self.assertEqual(json.loads(result.content)['protocol'],'agentone-conversation-v2')
        self.assertEqual(self.client.get(path,headers=self.bob).status_code,404)
        self.assertEqual(self.client.get(self.root+'/turns/foreign/artifacts/'+artifact['id']).status_code,404)
    def test_messages_paginate_without_dropping_or_duplicating_rows(self):
        worker=Worker(self.store,{'vm':execution.Adapter()})
        for n in range(6):
            self.assertEqual(self.turn(str(n),'question-'+str(n))[0].status_code,202);worker.tick()
        first=self.client.get(self.root).json();self.assertEqual(len(first['messages']),10);self.assertTrue(first['has_more'])
        second=self.client.get(self.root+'?after_seq='+str(first['next_cursor'])).json()
        self.assertEqual(len(second['messages']),2);self.assertFalse(second['has_more'])
        self.assertEqual(len({m['seq'] for m in first['messages']+second['messages']}),12)
        self.assertEqual(self.client.get(self.root+'?after_seq=-1').status_code,422)
    def test_offline_lifecycle_has_cas_and_persistent_receipt(self):
        path='/agentone/v2/publications/'+self.pub['id']+'/status'
        data={'expected_revision':0,'online':False}
        first=self.post(path,data,'offline');self.assertEqual(first.status_code,200,first.text)
        self.assertEqual(self.post(path,data,'offline').json(),first.json())
        self.assertEqual(self.post(path,data,'different-key').status_code,409)
        self.assertEqual(self.turn()[0].status_code,409)
    def test_attempt_limit_is_explicit_and_retries_remain_confirmable(self):
        for n in range(64):
            result,body=self.turn(str(n));self.assertEqual(result.status_code,202)
            self.client.post(self.root+'/turns/'+result.json()['id']+'/cancel',json={})
        overflow,_=self.turn('overflow');self.assertEqual(overflow.status_code,422);self.assertIn('attempt limit',overflow.text)
        self.assertEqual(self.post(self.root+'/turns',body,'63').json()['id'],result.json()['id'])
    def test_data_management_is_owner_scoped_and_revocation_is_durable(self):
        with self.store.tx() as con:con.execute('INSERT INTO memory_documents VALUES(?,?,?)',(self.conv['memory_id'],'last','{"private":123}'))
        path=self.root+'/data';self.assertEqual(self.client.get(path,headers=self.bob).status_code,404)
        self.assertEqual(self.client.get(path).json()['documents'][0]['value'],{'private':123})
        self.assertEqual(self.client.post(self.root+'/memory-delete',json={'key':'last'},headers=self.bob|{'Idempotency-Key':'foreign'}).status_code,404)
        self.assertEqual(self.post(self.root+'/memory-delete',{'key':'last'},'delete').status_code,200)
        self.assertEqual(self.client.get(path).json()['documents'],[])
        self.assertEqual(self.post(self.root+'/revoke',{'kind':'memory'},'revoke').status_code,200)
        self.assertIn({'kind':'memory','state':'REVOKED'},self.client.get(path).json()['bindings'])
        self.assertEqual(self.turn()[0].status_code,409)
    def test_file_removal_and_cleanup_are_explicit_owner_actions(self):
        self.assertEqual(self.post(self.root+'/csv',{'expected_version':0,'expected_workspace_revision':0,'csv_text':'amount\n450\n'},'csv').status_code,200)
        self.assertEqual(self.post(self.root+'/file-delete',{'name':'data.csv','expected_revision':1},'remove').status_code,200)
        self.assertEqual(self.client.get(self.root+'/workspace').json()['files'],[])
        self.assertEqual(self.post(self.root+'/lifecycle',{'action':'cleanup'},'premature').status_code,409)
        self.assertEqual(self.client.post(self.root+'/lifecycle',json={'action':'close'},headers=self.bob|{'Idempotency-Key':'foreign'}).status_code,404)
        self.assertEqual(self.post(self.root+'/lifecycle',{'action':'close','expected_revision':0},'close').status_code,200)
        self.assertEqual(self.post(self.root+'/lifecycle',{'action':'cleanup'},'cleanup').json()['state'],'DONE')
        self.assertEqual(self.client.get(self.root+'/data').json()['cleanup']['state'],'DONE')
    def test_draft_http_checks_release_and_default_are_scoped(self):
        body={k:self.registration[k] for k in ('name','source_b64','dependency_profile','input_mode','prompt_mode')}|{'mode':'byo','system':'original','policy':self.policy}
        created=self.post('/agentone/v2/drafts',body,'new');self.assertEqual(created.status_code,201,created.text);ref=created.json()['id'];path='/agentone/v2/drafts/'+ref
        self.assertEqual(self.client.get(path,headers=self.bob).status_code,404)
        checked=self.post(path+'/versions',{'expected_revision':0},'check');self.assertEqual(checked.status_code,200)
        release=self.post(path+'/releases',{'expected_revision':0,'purpose':'publish'},'release');self.assertEqual(release.status_code,201,release.text)
        self.assertEqual(release.json()['publication']['version_id'],checked.json()['version_id'])
        pub=release.json()['publication']['id']
        self.assertEqual(self.post(path+'/default',{'expected_revision':0,'publication_id':pub},'default').status_code,200)
        self.assertEqual(self.client.get(path).json()['revision'],1)

    def test_runtime_limits_are_truthful(self):
        value=self.client.get('/agentone/v2/capabilities').json()
        self.assertTrue(value['conversation_supported']);self.assertEqual(value['guest_context_bytes'],131072)
        self.assertEqual(value['capability_request_bytes'],65536)
        self.assertEqual(value['model_transport'],'conversation-v2')

if __name__=='__main__':unittest.main(verbosity=2)
