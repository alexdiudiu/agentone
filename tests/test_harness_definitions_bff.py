import io
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from tests import test_harness_bff as fixtures
from provider.harness_definitions_api import make_router


class DefinitionBFF(unittest.TestCase):
    tearDown=fixtures.HarnessBFFTests.tearDown
    post=fixtures.HarnessBFFTests.post
    def setUp(self):
        fixtures.HarnessBFFTests.setUp(self)
        self.upstream.app.include_router(make_router(self.store,self.api.user))
        self.payload={'name':'Reusable research','description':'Private configuration','body':self.body}
        self.root='harness-definitions'
    def create(self,key='definition'):
        return self.post(self.root,self.payload,key)
    def read(self,path,actor='developer'):
        return self.clients[actor].get('/console/v2/api/conversation/'+path)
    def test_saved_definition_version_and_instance_use_current_editor_without_execution(self):
        definition=self.create();ref=definition['id']
        version=self.post(self.root+'/'+ref+'/versions',{'expected_revision':0},'publish')
        instance=self.post(self.root+'/versions/'+version['id']+'/instances',{'name':'New Agent'},'instance')
        draft=self.read('drafts/'+instance['id']).json()
        self.assertEqual(draft['body']['name'],'New Agent')
        self.assertEqual(instance['harness_origin'],draft['harness_origin'])
        self.assertEqual(draft['harness_origin']['harness_version_id'],version['id'])
        listing=self.read(self.root)
        self.assertEqual(listing.status_code,200);self.assertNotIn('source_b64',listing.text)
        self.assertEqual(self.read(self.root+'/'+ref+'/versions').json()[0]['id'],version['id'])
        self.assertEqual(self.store.query('SELECT * FROM infra_executions'),[])
        self.assertEqual(self.store.query('SELECT * FROM long_memory_namespaces'),[])
    def test_admin_has_no_other_owner_content_bypass(self):
        ref=self.create()['id']
        self.assertEqual(self.read(self.root+'/'+ref,'reviewer').status_code,404)
        self.assertEqual(self.read(self.root,'reviewer').json(),[])
        self.post(self.root+'/'+ref+'/versions',{'expected_revision':0},'foreign','reviewer',404)
    def test_csrf_nested_identity_and_unknown_fields_are_rejected(self):
        path='/console/v2/api/conversation/'+self.root
        self.assertEqual(self.clients['developer'].post(path,json=self.payload,headers={'Origin':'https://console.test','Idempotency-Key':'csrf'}).status_code,403)
        self.post(self.root,self.payload|{'owner':'reviewer'},'owner',expect=422)
        payload=self.payload|{'body':self.body|{'owner':'reviewer'}}
        self.post(self.root,payload,'nested',expect=422)
        self.assertEqual(self.store.query('SELECT * FROM harness_definitions'),[])
    def test_unknown_or_query_routes_never_reach_provider(self):
        for path in [self.root+'?owner=reviewer',self.root+'/x/delete',self.root+'/versions/x/instances']:
            self.assertIn(self.read(path).status_code,(404,422))
        self.post(self.root+'/x/delete',{},'badroute',expect=404)
    def test_unknown_commit_outcome_replays_original_key_exactly_once(self):
        original=self.upstream.request;lost=[False]
        def lose(method,path,**kwargs):
            result=original(method,path,**kwargs)
            if method=='POST' and path=='/agentone/v4/'+self.root and not lost[0]:
                lost[0]=True
                raise HTTPError('http://fixture.invalid',503,'lost response',{},io.BytesIO(b'{}'))
            return result
        with patch.object(self.upstream,'request',side_effect=lose):
            self.post(self.root,self.payload,'lost',expect=503)
        pending=self.clients['developer'].get('/console/v2/api/requests').json()
        self.assertEqual(pending[0]['path'],self.root)
        self.assertEqual(self.clients['reviewer'].post('/console/v2/api/requests/lost/confirm',json={},headers=self.headers['reviewer']).status_code,404)
        replay=self.clients['developer'].post('/console/v2/api/requests/lost/confirm',json={},headers=self.headers['developer'])
        self.assertEqual(replay.status_code,200,replay.text)
        self.assertEqual(len(self.store.query('SELECT * FROM harness_definitions')),1)
        self.post(self.root,self.payload|{'name':'Changed'},'lost',expect=409)
    def test_cas_failure_releases_pending_and_archive_blocks_new_instance(self):
        ref=self.create()['id'];version=self.post(self.root+'/'+ref+'/versions',{'expected_revision':0},'version')
        self.post(self.root+'/'+ref+'/updates',self.payload|{'expected_revision':1},'stale',expect=409)
        self.assertEqual(self.clients['developer'].get('/console/v2/api/requests').json(),[])
        self.post(self.root+'/'+ref+'/archive',{'expected_revision':0},'archive')
        self.post(self.root+'/versions/'+version['id']+'/instances',{'name':'Blocked'},'blocked',expect=409)
        self.assertEqual(self.read(self.root+'/versions/'+version['id']).status_code,200)
    def test_owner_client_allows_only_explicit_v4_definition_operations(self):
        from console.accounts import Principal
        from console.v2_client import OwnerClient
        from pathlib import Path
        sent=[]
        client=OwnerClient(Path(self.tmp.name)/'users.json',lambda *args:sent.append(args) or {})
        who=Principal('local-id','developer','developer','developer')
        root='/agentone/v4/harness-definitions'
        client.call(who,root)
        client.call(who,root+'/versions/hver-1/instances','POST',{'name':'Agent'},'key')
        for route,method,body,key in [(root+'/x/delete','POST',{},'key'),('/agentone/v4/providers','GET',None,None),(root,'DELETE',None,None),(root,'POST',{},None),(root+'?owner=reviewer','GET',None,None)]:
            with self.assertRaises(ValueError):client.call(who,route,method,body,key)
        self.assertEqual(len(sent),2)
    def test_definition_request_large_enough_for_saved_agent_and_bounded(self):
        payload=self.payload|{'description':'d'*500,'body':self.body|{'system':'a'*4000}}
        self.post(self.root,payload,'large')
        self.post(self.root,self.payload|{'description':'a'*45001},'oversize',expect=413)


if __name__=='__main__':unittest.main()
