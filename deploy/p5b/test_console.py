import base64,hashlib,json,tempfile,unittest
from unittest.mock import patch
from tests.http_client import Client as TestClient
from console import app as m

class AuthorBoundary(unittest.TestCase):
 def setUp(self):
  self.c=TestClient(m.app,base_url='http://localhost:18180');self.c.cookies.set('agentone_console','test-session',path='/console');m.sessions['test-session']=10**12
  self.headers={'Origin':'http://localhost:18180','X-Console-Request':'1','Content-Type':'application/json','Idempotency-Key':'same'}
 def tearDown(self):self.c.close();m.sessions.pop('test-session',None)
 def test_body_limits_auth_owner_and_server_hash(self):
  data={'name':'source','source_b64':base64.b64encode(b'#'+b'x'*15000).decode(),'dependency_profile':'stdlib-v1'}
  guest=TestClient(m.app,base_url='http://localhost:18180')
  try:self.assertEqual(guest.get('/console/api/products').status_code,401)
  finally:guest.close()
  with patch.object(m,'config',return_value={'authoring_owner':'lab-builder'}),patch.object(m,'upstream',return_value={'id':'agent'}) as upstream:
   r=self.c.post('/console/api/products',json=data,headers=self.headers);self.assertEqual(r.status_code,201)
   self.assertEqual(upstream.call_args.kwargs['owner'],'lab-builder')
   self.assertEqual(upstream.call_args.args[2]['sha256'],hashlib.sha256(b'#'+b'x'*15000).hexdigest())
   self.assertEqual(upstream.call_args.args[3],'same')
   self.assertEqual(self.c.post('/console/api/run',json={'x':'x'*5000},headers=self.headers).status_code,413)
   self.assertEqual(self.c.post('/console/api/products',json=data|{'trusted':True},headers=self.headers).status_code,422)
   self.assertEqual(self.c.post('/console/api/products',json=data|{'owner':'user-a'},headers=self.headers).status_code,422)
  with patch.object(m,'config',return_value={}):self.assertEqual(self.c.get('/console/api/products').status_code,403)
 def test_dynamic_execution_scope_and_credential_omission(self):
  from fastapi import HTTPException
  with patch.object(m,'author_upstream',side_effect=HTTPException(404,'Resource not found')):
   self.assertEqual(self.c.get('/console/api/publications/pub-a/executions/foreign').status_code,404)
  self.assertEqual(self.c.post('/console/api/publications/pub/not-a-route',json={},headers=self.headers).status_code,404)
 def test_origin_and_registration_bound(self):
  data={'name':'x','source_b64':'a'*45000}
  self.assertEqual(self.c.post('/console/api/products',json=data,headers=self.headers).status_code,413)
  self.assertEqual(self.c.post('/console/api/products',json={},headers=self.headers|{'Origin':'http://evil'}).status_code,403)


class CSVBoundary(unittest.TestCase):
 def setUp(self):
  self.c=TestClient(m.app,base_url='http://localhost:18180');self.c.cookies.set('agentone_console','csv-session',path='/console');m.sessions['csv-session']=10**12
  self.h={'Origin':'http://localhost:18180','X-Console-Request':'1','Content-Type':'application/json','Idempotency-Key':'same-upload'}
 def tearDown(self):self.c.close();m.sessions.pop('csv-session',None)
 def test_upload_size_identity_key_and_unknown_fields(self):
  data={'expected_workspace_revision':2,'csv_text':'amount\n1\n'}
  with patch.object(m,'config',return_value={'authoring_owner':'lab-builder'}),patch.object(m,'upstream',return_value={'revision':3}) as upstream:
   r=self.c.post('/console/api/publications/pub-1/csv',json=data,headers=self.h);self.assertEqual(r.status_code,200)
   self.assertEqual(upstream.call_args.kwargs['owner'],'lab-builder');self.assertEqual(upstream.call_args.args[3],'same-upload')
   self.assertEqual(self.c.post('/console/api/publications/pub-1/csv',json=data|{'filename':'../secret'},headers=self.h).status_code,422)
   self.assertEqual(self.c.post('/console/api/publications/pub-1/csv',json=data|{'csv_text':'中'*5000},headers=self.h).status_code,413)
   self.assertEqual(self.c.post('/console/api/publications/pub-1/csv',json=data|{'csv_text':'x'*12001},headers=self.h).status_code,422)
   self.assertEqual(self.c.post('/console/api/publications/pub-1/csv',json=data|{'csv_text':'a\0b'},headers=self.h).status_code,422)
 def test_download_is_scoped_attachment_and_plain_text(self):
  data=b'<script>alert(1)</script>'
  with patch.object(m,'author_upstream',return_value={'workspace':{'files':{'report.md':base64.b64encode(data).decode()}}}):
   r=self.c.get('/console/api/publications/pub-1/files/report.md');self.assertEqual(r.status_code,200);self.assertEqual(r.data,data)
   self.assertIn('attachment',r.headers['Content-Disposition']);self.assertIn('text/plain',r.headers['Content-Type']);self.assertEqual(r.headers['X-Content-Type-Options'],'nosniff')
   self.assertEqual(self.c.get('/console/api/publications/pub-1/files/stats.json').status_code,404)
   self.assertEqual(self.c.get('/console/api/publications/pub-1/files/users.json').status_code,422)
  from fastapi import HTTPException
  with patch.object(m,'author_upstream',side_effect=HTTPException(404,'not found')):self.assertEqual(self.c.get('/console/api/publications/foreign/files/report.md').status_code,404)

if __name__=='__main__':unittest.main(verbosity=2)
