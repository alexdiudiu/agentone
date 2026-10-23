"""Actual Provider API + SQLite + V2 BFF, without Worker/model/guest execution."""
import base64,hashlib,importlib,io,json,os,secrets,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from fastapi.testclient import TestClient
from console.accounts import Accounts
from console.v2_app import create_app
from console.v2_client import OwnerClient,UpstreamError

class ResourceIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory();cls.root=Path(cls.tmp.name);cls.credentials=cls.root/'users.json'
        cls.users={uid:{'role':'user','token':secrets.token_urlsafe(32),'grants':['register','publish','invoke','workspace_write']} for uid in ['dev-alice','dev-bob','lab-builder']}
        cls.credentials.write_text(json.dumps(cls.users));cls.env=patch.dict(os.environ,{'PROVIDER_DATA':str(cls.root/'provider'),'PROVIDER_USERS':str(cls.credentials)});cls.env.start()
        cls.provider=importlib.import_module('provider.api');cls.p=TestClient(cls.provider.app);cls.provider.store.init();cls.provider.store.seed_users(cls.users)
        cls.accounts=Accounts(cls.root/'identity');cls.password=secrets.token_urlsafe(24);cls.alice=cls.accounts.create('alice',cls.password,'dev-alice');cls.bob=cls.accounts.create('bob',cls.password,'dev-bob','admin')
        def transport(path,method,payload,headers):
            r=cls.p.request(method,path,content=None if payload is None else json.dumps(payload),headers=headers)
            if r.status_code>=400:raise HTTPError('http://loopback.invalid',r.status_code,'private upstream error',{},io.BytesIO(r.content))
            return r.content if headers.get('Accept')=='application/octet-stream' else r.json()
        cls.owner_client=OwnerClient(cls.credentials,transport)
        cls.app=create_app(cls.accounts,('https://console.test',),client=cls.owner_client)
        cls.a=TestClient(cls.app,base_url='https://console.test');cls.b=TestClient(cls.app,base_url='https://console.test')
        cls.headers={}
        for name,client in [('alice',cls.a),('bob',cls.b)]:
            r=client.post('/console/v2/api/login',json={'username':name,'password':cls.password},headers={'Origin':'https://console.test'});assert r.status_code==200,r.text
            cls.headers[name]={'Origin':'https://console.test','X-CSRF-Token':r.json()['csrf']}
        cls.source=b'import json;print(json.dumps({"protocol":"agentone-python-v1","result":{}}))'
        cls.resources={}
        for name,client in [('alice',cls.a),('bob',cls.b)]:
            h=cls.headers[name]|{'Idempotency-Key':'same-register-key'}
            r=client.post('/console/v2/api/products',json={'name':'Private '+name,'source_b64':base64.b64encode(cls.source).decode()},headers=h);assert r.status_code==201,r.text;product=r.json()
            r=client.post('/console/v2/api/products/'+product['id']+'/publications',json={'memory_operations':['get','put']},headers=h|{'Idempotency-Key':'publish'});assert r.status_code==201,r.text;pub=r.json()
            r=client.post('/console/v2/api/publications/'+pub['id']+'/csv',json={'expected_workspace_revision':0,'csv_text':'amount\n'+('101' if name=='alice' else '202')+'\n'},headers=h|{'Idempotency-Key':'csv'});assert r.status_code==200,r.text
            r=client.post('/console/v2/api/publications/'+pub['id']+'/executions',json={'expected_workspace_revision':1,'input':{}},headers=h|{'Idempotency-Key':'invoke'});assert r.status_code==202,r.text;execution=r.json()
            # Privileged fixture: tests authorization of actual artifact routes, not Agent output.
            cls.provider.store.artifact(execution['id'],'report.md',('Fixture report for '+name).encode())
            artifact=cls.provider.store.query('SELECT id FROM artifacts WHERE execution_id=?',(execution['id'],))[0]['id']
            cls.resources[name]={'product':product,'pub':pub,'execution':execution,'artifact':artifact}
    @classmethod
    def tearDownClass(cls):
        for client in [cls.a,cls.b,cls.p]:client.close()
        cls.env.stop();cls.tmp.cleanup()
    def path(self,who,suffix=''):return '/console/v2/api/publications/'+self.resources[who]['pub']['id']+suffix
    def test_01_login_lists_are_owner_scoped_even_for_console_admin(self):
        for name,client in [('alice',self.a),('bob',self.b)]:
            d=client.get('/console/v2/api/products');self.assertEqual(d.status_code,200)
            self.assertEqual([x['name'] for x in d.json()['products']],['Private '+name]);self.assertEqual(len(d.json()['publications']),1)
            self.assertEqual(client.get('/console/v2/api/me').json()['user']['owner'],'dev-'+name)
            for record in self.users.values():self.assertNotIn(record['token'],d.text)
    def test_02_foreign_detail_files_session_memory_execution_and_artifact_denied(self):
        for current,foreign,client in [('alice','bob',self.a),('bob','alice',self.b)]:
            f=self.resources[foreign];eid=f['execution']['id'];aid=f['artifact']
            for suffix in ['', '/files/data.csv','/session','/memory','/executions/'+eid,'/executions/'+eid+'/artifacts/'+aid]:
                with self.subTest(current=current,suffix=suffix):
                    r=client.get(self.path(foreign,suffix));self.assertEqual(r.status_code,404);self.assertNotIn('Private '+foreign,r.text)
            own_pub=self.path(current)
            self.assertEqual(client.get(own_pub+'/executions/'+eid).status_code,404)
            self.assertEqual(client.get(own_pub+'/executions/'+self.resources[current]['execution']['id']+'/artifacts/'+aid).status_code,404)
    def test_03_foreign_mutations_denied_and_queued_execution_unchanged(self):
        for name,foreign,client in [('alice','bob',self.a),('bob','alice',self.b)]:
            f=self.resources[foreign];h=self.headers[name]|{'Idempotency-Key':'foreign'}
            for path,body in [(self.path(foreign,'/csv'),{'expected_workspace_revision':1,'csv_text':'amount\n999\n'}),(self.path(foreign,'/executions'),{'expected_workspace_revision':1,'input':{}}),(self.path(foreign,'/executions/'+f['execution']['id']+'/cancel'),{}),('/console/v2/api/products/'+f['product']['id']+'/publications',{})]:
                self.assertEqual(client.post(path,json=body,headers=h).status_code,404)
            state=self.provider.store.query('SELECT state FROM infra_executions WHERE id=?',(f['execution']['id'],))[0]['state'];self.assertEqual(state,'QUEUED')
    def test_04_own_workspace_session_memory_and_artifact_are_real(self):
        for name,client in [('alice',self.a),('bob',self.b)]:
            r=client.get(self.path(name));self.assertEqual(r.status_code,200);self.assertEqual(r.json()['workspace']['revision'],1);self.assertEqual(r.json()['workspace']['files'][0]['name'],'data.csv');self.assertNotIn('owner',r.json()['workspace'])
            expected=b'amount\n101\n' if name=='alice' else b'amount\n202\n'
            r=client.get(self.path(name,'/files/data.csv'));self.assertEqual(r.content,expected);self.assertIn('attachment',r.headers['content-disposition'])
            self.assertEqual(client.get(self.path(name,'/session')).json()['id'],self.resources[name]['pub']['session_id'])
            self.assertEqual(client.get(self.path(name,'/memory')).json()['memory']['id'],self.resources[name]['pub']['memory_id'])
            e=self.resources[name];r=client.get(self.path(name,'/executions/'+e['execution']['id']+'/artifacts/'+e['artifact']));self.assertEqual(r.content,('Fixture report for '+name).encode());self.assertIn('text/plain',r.headers['content-type'])
    def test_05_csrf_identity_forgery_and_route_boundaries(self):
        for name,client in [('alice',self.a),('bob',self.b)]:
            body={'name':'bad','source_b64':base64.b64encode(self.source).decode(),'owner':'lab-builder'}
            self.assertEqual(client.post('/console/v2/api/products',json=body,headers=self.headers[name]|{'Idempotency-Key':'forged'}).status_code,422)
            self.assertEqual(client.post(self.path(name,'/csv'),json={'expected_workspace_revision':1,'csv_text':'amount\n3\n'},headers={'Origin':'https://console.test','Idempotency-Key':'csrf'}).status_code,403)
            self.assertEqual(client.get('/console/v2/api/admin/runtime-leases').status_code,404)
            self.assertEqual(client.get(self.path(name,'/files/not-allowed.html')).status_code,404)
            self.assertEqual(client.get('/console/v2/static/../../users.json').status_code,404)
    def test_06_idempotency_is_preserved_across_bff(self):
        for name,client in [('alice',self.a),('bob',self.b)]:
            data={'name':'Private '+name,'source_b64':base64.b64encode(self.source).decode()};h=self.headers[name]|{'Idempotency-Key':'same-register-key'}
            r=client.post('/console/v2/api/products',json=data,headers=h);self.assertEqual(r.status_code,201);self.assertEqual(r.json()['id'],self.resources[name]['product']['id'])
            self.assertEqual(client.post('/console/v2/api/products',json=data|{'name':'different'},headers=h).status_code,409)
            r=client.post(self.path(name,'/executions'),json={'expected_workspace_revision':1,'input':{}},headers=h|{'Idempotency-Key':'invoke'});self.assertEqual(r.json()['id'],self.resources[name]['execution']['id'])
    def test_07_error_and_host_log_redaction(self):
        e=self.resources['alice']['execution']['id']
        with self.provider.store.tx() as c:
            c.execute("UPDATE infra_executions SET error='PRIVATE_INTERNAL_ERROR_PATH' WHERE id=?",(e,))
            c.execute("UPDATE runtime_jobs SET log='PRIVATE_GUEST_LOG' WHERE execution_id=?",(e,))
            self.provider.store.event(c,e,'DIAGNOSTIC','PRIVATE_HOST_PATH')
        r=self.a.get(self.path('alice','/executions/'+e));self.assertEqual(r.status_code,200)
        for secret in ['PRIVATE_INTERNAL_ERROR_PATH','PRIVATE_GUEST_LOG','PRIVATE_HOST_PATH']:self.assertNotIn(secret,r.text)
    def test_08_permission_revocation_and_own_cancel(self):
        with self.provider.store.tx() as c:c.execute("DELETE FROM owner_grants WHERE owner='dev-alice' AND permission='invoke'")
        eid=self.resources['alice']['execution']['id'];self.assertEqual(self.a.post(self.path('alice','/executions/'+eid+'/cancel'),json={},headers=self.headers['alice']).status_code,403)
        with self.provider.store.tx() as c:c.execute("INSERT INTO owner_grants VALUES('dev-alice','invoke')")
        for name,client in [('alice',self.a),('bob',self.b)]:
            eid=self.resources[name]['execution']['id'];r=client.post(self.path(name,'/executions/'+eid+'/cancel'),json={},headers=self.headers[name]);self.assertEqual(r.status_code,200);self.assertEqual(r.json()['state'],'CANCELED');self.assertEqual(r.json()['leases'],[])
    def test_09_session_cookie_forgery_and_disable(self):
        guest=TestClient(self.app,base_url='https://console.test');guest.cookies.set('agentone_v2_session',secrets.token_urlsafe(32),path='/console/v2')
        self.assertEqual(guest.get('/console/v2/api/products').status_code,401);guest.close()
        self.accounts.disable(self.bob.id);self.assertEqual(self.b.get('/console/v2/api/products').status_code,401)

class ResourceErrorBoundaries(unittest.TestCase):
    def test_private_error_body_and_network_unknown_are_not_forwarded(self):
        tmp=tempfile.TemporaryDirectory();root=Path(tmp.name);password=secrets.token_urlsafe(24);accounts=Accounts(root/'id');accounts.create('alice',password,'dev-alice');creds=root/'users.json';creds.write_text(json.dumps({'dev-alice':{'role':'user','token':secrets.token_urlsafe(32)}}))
        def transport(*args):raise HTTPError('http://loopback.invalid',409,'PRIVATE_SUPPLIER_BODY',{},io.BytesIO(b'PRIVATE_SUPPLIER_BODY'))
        owner=OwnerClient(creds,transport);client=TestClient(create_app(accounts,('https://console.test',),client=owner),base_url='https://console.test')
        r=client.post('/console/v2/api/login',json={'username':'alice','password':password},headers={'Origin':'https://console.test'});self.assertEqual(r.status_code,200)
        r=client.get('/console/v2/api/products');self.assertEqual(r.status_code,409);self.assertNotIn('PRIVATE_SUPPLIER_BODY',r.text)
        owner.transport=lambda *args:(_ for _ in ()).throw(TimeoutError('PRIVATE_NETWORK_ERROR'))
        r=client.get('/console/v2/api/products');self.assertEqual(r.status_code,503);self.assertNotIn('PRIVATE_NETWORK_ERROR',r.text);client.close();tmp.cleanup()

if __name__=='__main__':unittest.main(verbosity=2)
