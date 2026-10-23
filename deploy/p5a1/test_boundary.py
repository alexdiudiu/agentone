"""Run inside console image: stdlib HTTP checks against the deployed BFF."""
import http.cookiejar,json,os,sys,unittest,urllib.error,urllib.request
from pathlib import Path
from unittest.mock import patch
from console import app as module

class DeployedBoundary(unittest.TestCase):
 @classmethod
 def setUpClass(cls):
  cls.origin='http://192.168.12.215:18180';cls.jar=http.cookiejar.CookieJar();cls.client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cls.jar))
 def req(self,path,body=None,headers=None,client=None):
  h={'Origin':self.origin,'X-Console-Request':'1','Content-Type':'application/json'};h.update(headers or {})
  req=urllib.request.Request(self.origin+'/console/api'+path,headers=h,data=json.dumps(body).encode() if body is not None else None)
  try:
   with (client or self.client).open(req,timeout=20) as r:return r.status,r.read(),r.headers
  except urllib.error.HTTPError as e:return e.code,e.read(),e.headers
 def test_01_unauthenticated(self):
  self.assertEqual(self.req('/state',client=urllib.request.build_opener())[0],401)
 def test_02_host_origin_csrf(self):
  self.assertEqual(self.req('/state',headers={'Host':'attacker.invalid'})[0],403)
  self.assertEqual(self.req('/login',{'code':'x'},headers={'Origin':'http://attacker.invalid'})[0],403)
  self.assertEqual(self.req('/login',{'code':'x'},headers={'X-Console-Request':'0'})[0],403)
 def test_03_login(self):
  code=sys.stdin.read().strip()
  status,_,headers=self.req('/login',{'code':code});self.assertEqual(status,200)
  self.assertIn('HttpOnly',headers['Set-Cookie']);self.assertIn('SameSite=strict',headers['Set-Cookie'])
  self.assertIn("script-src 'self'",headers['Content-Security-Policy'])
 def test_04_scope_and_validation(self):
  self.assertEqual(self.req('/executions/not-in-preset')[0],404)
  self.assertEqual(self.req('/executions/not-in-preset/cancel',{})[0],404)
  self.assertEqual(self.req('/run',{'runtime_kind':'unsupported','question':'x','expected_workspace_revision':0})[0],422)
  self.assertEqual(self.req('/run',{'runtime_kind':'vm','question':'x','expected_workspace_revision':0,'url':'http://bad'})[0],422)
  self.assertEqual(self.req('/run',{'runtime_kind':'vm','question':'x','expected_workspace_revision':0})[0],422)
 def test_05_state_no_secrets(self):
  status,data,_=self.req('/state');self.assertEqual(status,200)
  users=json.loads(Path('/run/secrets/users.json').read_text())
  for u in users.values():self.assertNotIn(u['token'].encode(),data)
  for denied in (b'code_hash',b'/opt/',b'/var/lib/',b'Authorization',b'revisions'):
   self.assertNotIn(denied,data)
 def test_06_logout_revokes(self):
  old=next(iter(self.jar)).value
  self.assertEqual(self.req('/logout',{})[0],200)
  self.assertEqual(self.req('/state',headers={'Cookie':'agentone_console='+old},client=urllib.request.build_opener())[0],401)
 def test_07_login_rate_limit(self):
  client=urllib.request.build_opener()
  for _ in range(5):self.assertEqual(self.req('/login',{'code':'wrong'},client=client)[0],401)
  self.assertEqual(self.req('/login',{'code':'wrong'},client=client)[0],429)

class Contracts(unittest.TestCase):
 def test_container_cannot_bypass_missing_preset_or_claim_trust(self):
  from fastapi import HTTPException
  from pydantic import ValidationError
  req=type('Request',(),{'headers':{'idempotency-key':'container-key'}})()
  payload=module.Run(runtime_kind='container',question='ask',expected_workspace_revision=0)
  with patch.object(module,'config',return_value={'revisions':{}}),patch.object(module,'upstream') as call:
   with self.assertRaises(HTTPException) as error:module.run(payload,req,True)
   self.assertEqual(error.exception.status_code,422);call.assert_not_called()
  with self.assertRaises(ValidationError):module.Run(runtime_kind='container',question='ask',expected_workspace_revision=0,trusted=True)
 def test_retry_preserves_body_and_key(self):
  c={'session_id':'session-demo','revisions':{'vm':'revision-demo'}}
  req=type('Request',(),{'headers':{'idempotency-key':'same-key'}})()
  payload=module.Run(runtime_kind='vm',question='ask',expected_workspace_revision=3)
  with patch.object(module,'config',return_value=c),patch.object(module,'upstream',return_value={'id':'e','leases':[]}) as call:
   module.run(payload,req,True);module.run(payload,req,True)
   self.assertEqual(call.call_args_list[0],call.call_args_list[1])
   self.assertEqual(call.call_args.args[-1],'same-key')
 def test_cancel_is_terminal_without_failure(self):
  self.assertIn('CANCELED',module.TERMINAL)
  self.assertIsNone(module.summary({'state':'CANCELED','error':'USER_CANCELED'})['error'])
 def test_internal_fields_omitted(self):
  result=module.summary({'id':'e','request':{'token':'secret'},'error':'/private/path','plan':{'runtime_kind':'vm'},'leases':[{'state':'ACTIVE','backend_instance_id':'private'}]})
  self.assertNotIn('request',result);self.assertNotIn('/private',json.dumps(result));self.assertFalse(result['resources_released'])

if __name__=='__main__':unittest.main(verbosity=2)
