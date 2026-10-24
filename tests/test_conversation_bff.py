import io,json,secrets,unittest
from pathlib import Path
from urllib.error import HTTPError
from fastapi import FastAPI,Header,HTTPException
from fastapi.testclient import TestClient
from console.accounts import Accounts
from console.v2_app import create_app
from console.v2_client import OwnerClient
from provider.conversation_api import make_router
from tests import test_conversations_core as core

class BFF(unittest.TestCase):
 def setUp(self):
  core.ConversationsCore.setUp(self)
  self.accounts=Accounts(Path(self.tmp.name)/'identity');self.password=secrets.token_urlsafe(24)
  for name in ('alice','bob'):self.accounts.create(name,self.password,name)
  creds=Path(self.tmp.name)/'credentials.json';creds.write_text(json.dumps(self.users))
  def authenticate(authorization:str=Header(default='')):
   for name,record in self.users.items():
    if authorization=='Bearer '+record['token']:return {'id':name,'role':'user'}
   raise HTTPException(401)
  app=FastAPI();app.include_router(make_router(self.store,authenticate));self.provider=TestClient(app);self.drop=False
  def transport(path,method,body,headers):
   r=self.provider.request(method,path,json=body,headers=headers)
   if self.drop:self.drop=False;raise ConnectionError('Response lost')
   if r.status_code>=400:raise HTTPError('http://test',r.status_code,'private',{},io.BytesIO(r.content))
   return r.content if headers.get('Accept')=='application/octet-stream' else r.json()
  self.owner=OwnerClient(creds,transport);self.app=create_app(self.accounts,('https://console.test',),client=self.owner)
  self.clients={};self.headers={}
  for name in ('alice','bob'):
   c=TestClient(self.app,base_url='https://console.test');self.clients[name]=c
   r=c.post('/console/v2/api/login',json={'username':name,'password':self.password},headers={'Origin':'https://console.test'})
   self.headers[name]={'Origin':'https://console.test','X-CSRF-Token':r.json()['csrf'],'Idempotency-Key':'original'}
  self.a=self.clients['alice'];self.b=self.clients['bob'];self.base='/console/v2/api';self.convpath='/conversation/conversations/'+self.conv['id']
 def tearDown(self):
  for c in self.clients.values():c.close()
  self.provider.close();core.ConversationsCore.tearDown(self)
 def post(self,path,body={},name='alice',key='original'):
  return self.clients[name].post(self.base+path,json=body,headers=self.headers[name]|{'Idempotency-Key':key})
 def test_owner_download_and_mutation_boundaries(self):
  self.assertEqual(self.a.get(self.base+self.convpath).status_code,200)
  self.assertEqual(self.b.get(self.base+self.convpath).status_code,404)
  self.assertEqual(self.post(self.convpath+'/csv',{'expected_version':0,'expected_workspace_revision':0,'csv_text':'amount\n450\n'}).status_code,200)
  self.assertEqual(self.a.get(self.base+self.convpath+'/files/data.csv').content,b'amount\n450\n')
  self.assertEqual(self.b.get(self.base+self.convpath+'/files/data.csv').status_code,404)
  self.assertEqual(self.post('/requests/original/confirm',name='bob').status_code,404)
  self.assertEqual(self.a.get(self.base+self.convpath+'?after_seq=0').status_code,200)
  self.assertEqual(self.a.get(self.base+self.convpath+'?owner=bob').status_code,422)
  self.assertEqual(self.a.get(self.base+'/conversation/admin/resources').status_code,404)
 def test_lost_response_rebuilt_console_confirms_one_turn(self):
  self.drop=True;body={'expected_version':0,'expected_workspace_revision':0,'input':{'text':'hello'}}
  self.assertEqual(self.post(self.convpath+'/turns',body).status_code,503)
  self.assertEqual(len(self.a.get(self.base+'/requests').json()),1)
  self.assertEqual(self.b.get(self.base+'/requests').json(),[])
  self.assertEqual(self.post(self.convpath+'/turns',body,key='new-key').status_code,409)
  # Rebuild the app over the same identity DB, preserving authenticated sessions.
  rebuilt=TestClient(create_app(Accounts(self.accounts.root),('https://console.test',),client=self.owner),base_url='https://console.test');rebuilt.cookies.update(self.a.cookies)
  r=rebuilt.post(self.base+'/requests/original/confirm',json={},headers=self.headers['alice']);self.assertEqual(r.status_code,200,r.text)
  self.assertEqual(len(self.store.query('SELECT * FROM conversation_turns')),1)
  self.assertEqual(rebuilt.post(self.base+'/requests/original/ack',json={},headers=self.headers['alice']).status_code,200)
  self.assertEqual(rebuilt.get(self.base+'/requests').json(),[]);rebuilt.close()
 def test_journal_cannot_change_payload_or_forge_owner(self):
  body={'expected_version':0,'expected_workspace_revision':0,'input':{'text':'hello'}}
  self.assertEqual(self.post(self.convpath+'/turns',body).status_code,200)
  self.assertEqual(self.post(self.convpath+'/turns',body|{'input':{'text':'changed'}}).status_code,409)
  self.assertEqual(self.post(self.convpath+'/turns',body|{'owner':'bob'}).status_code,422)
 def test_cached_request_rechecks_revoked_permission(self):
  body={'expected_version':0,'expected_workspace_revision':0,'input':{'text':'hello'}}
  self.post(self.convpath+'/turns',body)
  with self.store.tx() as c:c.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='invoke'")
  self.assertEqual(self.post('/requests/original/confirm').status_code,403)
 def test_post_requires_origin_csrf_and_large_body_budget(self):
  self.assertEqual(self.a.post(self.base+self.convpath+'/turns',json={},headers={'Origin':'https://console.test'}).status_code,403)
  self.assertEqual(self.post('/conversation/products',self.registration|{'name':'Large source','source_b64':'x'*45001}).status_code,413)

if __name__=='__main__':unittest.main()
