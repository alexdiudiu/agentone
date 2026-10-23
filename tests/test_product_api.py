"""Run inside the immutable provider image, with HTTP validation and auth dependencies."""
import base64,hashlib,tempfile,unittest
from fastapi import FastAPI
from tests.http_client import Client as TestClient
from provider.db import Store
from provider.product_api import make_router

class ProductHTTP(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.store=Store(self.tmp.name);self.store.init();self.store.seed_users({'member':{'token':'t'*40,'role':'user','grants':['register','publish','invoke']}})
  app=FastAPI();app.include_router(make_router(self.store,lambda:{'id':'member'},lambda eid,who:{'id':eid}))
  self.c=TestClient(app);self.data={'name':'example','source_b64':base64.b64encode(b'print(1)').decode(),'sha256':hashlib.sha256(b'print(1)').hexdigest()};self.h={'Idempotency-Key':'reg'}
 def tearDown(self):self.c.close();self.tmp.cleanup()
 def test_contract_and_publish_permission_boundaries(self):
  self.assertEqual(self.c.post('/agentone/v1/products',json=self.data).status_code,422)
  for field in ['owner','trusted','url']:
   self.assertEqual(self.c.post('/agentone/v1/products',json=self.data|{field:'bad'},headers=self.h).status_code,422)
  r=self.c.post('/agentone/v1/products',json=self.data,headers=self.h);self.assertEqual(r.status_code,201);ref=r.json()['id']
  for payload in [{'trusted':True},{'model':True},{'runtime_kind':'container'},{'model':'false'},{'mcp_tools':['fake']}]:
   expected=404 if payload=={'model':True} else 422
   self.assertEqual(self.c.post('/agentone/v1/products/'+ref+'/publications',json=payload,headers=self.h).status_code,expected)
  self.assertEqual(self.store.query('SELECT count(*) n FROM agent_workspaces')[0]['n'],0)
  p=self.c.post('/agentone/v1/products/'+ref+'/publications',json={},headers=self.h);self.assertEqual(p.status_code,201)
  path='/agentone/v1/publications/'+p.json()['id']+'/executions'
  self.assertEqual(self.c.post(path,json={'expected_workspace_revision':0,'session_id':'foreign'},headers=self.h).status_code,422)
  self.assertEqual(self.c.post(path,json={'expected_workspace_revision':0,'input':{}},headers=self.h).status_code,202)

if __name__=='__main__':unittest.main(verbosity=2)
