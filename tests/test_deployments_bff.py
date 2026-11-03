import io
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from console.accounts import Principal
from console.v2_client import OwnerClient
from provider.deployments_api import make_router
from tests import test_harness_bff as fixtures


class DeploymentBFF(unittest.TestCase):
    tearDown=fixtures.HarnessBFFTests.tearDown
    post=fixtures.HarnessBFFTests.post
    def setUp(self):
        fixtures.HarnessBFFTests.setUp(self)
        self.upstream.app.include_router(make_router(self.store,self.api.user))
        self.draft=self.post('drafts',self.body,'draft')
        self.pub=self.post('drafts/'+self.draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'publish')['publication']
    def create(self,key='service'):
        return self.post('deployments',{'name':'Stable endpoint','publication_id':self.pub['id']},key)
    def read(self,path,actor='developer'):
        return self.clients[actor].get('/console/v2/api/conversation/'+path)
    def test_create_endpoint_session_origin_and_turn_admission(self):
        d=self.create();path='endpoints/'+d['id']+'/conversations'
        c=self.post(path,{},'session');cid=c['conversation_id']
        # A reopened v2 chat retains its Endpoint, rather than silently using direct publish calls.
        origin=self.read('conversations/'+cid).json()['deployment_origin']
        self.assertEqual(origin['deployment_id'],d['id']);self.assertEqual(origin['generation'],1)
        turn=self.post(path+'/'+cid+'/turns',{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'hello'}},'turn')
        self.assertEqual(turn['generation'],1)
        self.assertEqual(self.read(path+'/'+cid+'?after_seq=0').json()['turns'][0]['id'],turn['id'])
        self.assertEqual(self.read('deployments/'+d['id']+'/generations').json()[0]['publication_id'],self.pub['id'])
        self.assertEqual(len(self.store.query('SELECT * FROM infra_executions')),1)
    def test_cleanup_scrubs_endpoint_input_from_console_request_journal(self):
        d=self.create();root='endpoints/'+d['id']+'/conversations';c=self.post(root,{},'session');cid=c['conversation_id']
        path=root+'/'+cid+'/turns'
        turn=self.post(path,{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'private endpoint input'}},'private-turn')
        with self.accounts.tx() as con:
            before=con.execute("SELECT payload FROM product_requests WHERE request_key='private-turn'").fetchone()[0]
        self.assertIn('private endpoint input',before)
        self.post('conversations/'+cid+'/turns/'+turn['id']+'/cancel',{},'cancel')
        version=self.read('conversations/'+cid).json()['version']
        self.post('conversations/'+cid+'/lifecycle',{'action':'close','expected_revision':version},'close')
        cleaned=self.post('conversations/'+cid+'/lifecycle',{'action':'cleanup'},'cleanup')
        self.assertEqual(cleaned['state'],'DONE')
        with self.accounts.tx() as con:
            after=con.execute("SELECT payload FROM product_requests WHERE request_key='private-turn'").fetchone()[0]
            unrelated=con.execute("SELECT payload FROM product_requests WHERE request_key='service'").fetchone()[0]
        self.assertEqual(after,'{}');self.assertIn('Stable endpoint',unrelated)
    def test_console_admin_and_cross_service_conversations_are_isolated(self):
        d=self.create();other=self.create('other');path='endpoints/'+d['id']+'/conversations'
        c=self.post(path,{},'session');cid=c['conversation_id']
        self.assertEqual(self.read('deployments/'+d['id'],'reviewer').status_code,404)
        self.assertEqual(self.read('deployments','reviewer').json(),[])
        self.assertEqual(self.read('endpoints/'+other['id']+'/conversations/'+cid).status_code,404)
        self.post('endpoints/'+other['id']+'/conversations/'+cid+'/turns',{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'hello'}},'foreign',expect=404)
    def test_endpoint_timeout_confirms_original_request_once(self):
        d=self.create();path='endpoints/'+d['id']+'/conversations';original=self.upstream.request;lost=[False]
        def lose(method,url,**kwargs):
            result=original(method,url,**kwargs)
            if method=='POST' and url=='/agentone/v4/'+path and not lost[0]:
                lost[0]=True;raise HTTPError('http://fixture.invalid',503,'lost response',{},io.BytesIO(b'{}'))
            return result
        with patch.object(self.upstream,'request',side_effect=lose):self.post(path,{},'lost',expect=503)
        self.assertEqual(len(self.store.query('SELECT * FROM deployment_conversations')),1)
        confirmed=self.clients['developer'].post('/console/v2/api/requests/lost/confirm',json={},headers=self.headers['developer'])
        self.assertEqual(confirmed.status_code,200,confirmed.text)
        self.assertEqual(len(self.store.query('SELECT * FROM deployment_conversations')),1)
        self.assertEqual(self.read('conversations/'+confirmed.json()['conversation_id']).json()['deployment_origin']['deployment_id'],d['id'])
    def test_disabled_endpoint_origin_and_old_turn_cannot_be_submitted(self):
        d=self.create();path='endpoints/'+d['id']+'/conversations';c=self.post(path,{},'session');cid=c['conversation_id']
        self.post('deployments/'+d['id']+'/status',{'expected_revision':0,'enabled':False},'disable')
        self.assertEqual(self.read('conversations/'+cid).json()['deployment_origin']['state'],'DISABLED')
        self.post(path+'/'+cid+'/turns',{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'hello'}},'blocked',expect=409)
        self.assertEqual(self.store.query('SELECT * FROM infra_executions'),[])
    def test_csrf_query_and_identity_fields_rejected_without_side_effect(self):
        path='/console/v2/api/conversation/deployments'
        self.assertEqual(self.clients['developer'].post(path,json={},headers={'Origin':'https://console.test','Idempotency-Key':'csrf'}).status_code,403)
        self.post('deployments',{'name':'Bad','publication_id':self.pub['id'],'owner':'reviewer'},'forged',expect=422)
        self.post('deployments',{'name':'x'*5000,'publication_id':self.pub['id']},'large',expect=413)
        d=self.create();c=self.post('endpoints/'+d['id']+'/conversations',{},'session');path='endpoints/'+d['id']+'/conversations/'+c['conversation_id']
        for query in ['?owner=reviewer','?after_seq=0&after_seq=1','?after_seq=-1','?after_seq=0&token=hidden']:
            self.assertEqual(self.read(path+query).status_code,422)
        self.assertEqual(self.read('deployments/'+d['id']+'?after_seq=0').status_code,422)
    def test_fixed_proxy_method_route_and_cursor_allowlist(self):
        sent=[];client=OwnerClient(Path(self.tmp.name)/'users.json',lambda *args:sent.append(args) or {})
        who=Principal('local-id','developer','developer','developer');root='/agentone/v4/'
        client.call(who,root+'deployments')
        client.call(who,root+'endpoints/deploy-1/conversations/conv-1?after_seq=10')
        client.call(who,root+'endpoints/deploy-1/conversations/conv-1/turns','POST',{},'key')
        for path,method,body,key in [('providers','GET',None,None),('deployments/x/delete','POST',{},'key'),('deployments','DELETE',None,None),('endpoints/x/conversations/c/turns','POST',{},None),('endpoints/x/conversations/c?after_seq=1','POST',{},'key'),('endpoints/x/conversations/c?after_seq=1&owner=reviewer','GET',None,None)]:
            with self.assertRaises(ValueError):client.call(who,root+path,method,body,key)
        self.assertEqual(len(sent),3)
    def test_switch_rollback_and_old_origin_remain_fixed(self):
        d=self.create();old=self.post('endpoints/'+d['id']+'/conversations',{},'old-session')
        self.post('drafts/'+self.draft['id'],{'expected_revision':0,'body':self.body|{'system':'Version two'}},'edit')
        pub=self.post('drafts/'+self.draft['id']+'/releases',{'expected_revision':1,'purpose':'publish'},'new-release')['publication']
        switched=self.post('deployments/'+d['id']+'/targets',{'expected_revision':0,'publication_id':pub['id']},'switch')
        self.assertEqual(switched['generation'],2)
        new=self.post('endpoints/'+d['id']+'/conversations',{},'new-session')
        old_view=self.read('conversations/'+old['conversation_id']).json();new_view=self.read('conversations/'+new['conversation_id']).json()
        self.assertEqual(old_view['deployment_origin']['generation'],1);self.assertEqual(new_view['deployment_origin']['generation'],2)
        self.assertNotEqual(old_view['publication']['snapshot']['system'],new_view['publication']['snapshot']['system'])
        rolled=self.post('deployments/'+d['id']+'/targets',{'expected_revision':1,'publication_id':self.pub['id']},'rollback')
        self.assertEqual(rolled['generation'],3);self.assertEqual(rolled['endpoint_path'],d['endpoint_path'])

if __name__=='__main__':unittest.main()
