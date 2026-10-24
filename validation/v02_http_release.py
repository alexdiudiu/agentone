"""Actual server BFF authorization and downloadable-byte acceptance, no model execution."""
import argparse,hashlib,http.cookiejar,json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor,ProxyHandler,Request,build_opener

class Client:
 def __init__(self,origin,account):
  self.origin=origin;self.opener=build_opener(ProxyHandler({}),HTTPCookieProcessor(http.cookiejar.CookieJar()));self.csrf=None
  status,value,_=self.call('/login',{'username':account['username'],'password':account['password']});assert status==200;self.csrf=value['csrf']
 def call(self,path,body=None,binary=False):
  headers={}
  if body is not None:
   headers.update({'Origin':self.origin,'Content-Type':'application/json'})
   if self.csrf:headers['X-CSRF-Token']=self.csrf
  request=Request(self.origin+'/console/v2/api'+path,headers=headers,data=None if body is None else json.dumps(body).encode(),method='GET' if body is None else 'POST')
  try:
   with self.opener.open(request,timeout=15) as response:status,raw,meta=response.status,response.read(262145),dict(response.headers)
  except HTTPError as error:status,raw,meta=error.code,error.read(262145),dict(error.headers)
  assert len(raw)<=262144
  return status,raw if binary else json.loads(raw),meta

def main():
 p=argparse.ArgumentParser();p.add_argument('--credentials',required=True);p.add_argument('--conversation',required=True);args=p.parse_args();config=json.loads(Path(args.credentials).read_text());origin=config['url'].split('/console/')[0]
 a=Client(origin,config['accounts'][0]);b=Client(origin,config['accounts'][1]);root='/conversation/conversations/'+args.conversation
 try:
  status,view,_=a.call(root);assert status==200 and len(view['turns'])==3
  status,raw,headers=a.call(root+'/files/report.md',binary=True);assert status==200 and b'MVP-' in raw and b'500' in raw
  assert 'attachment' in next(v for k,v in headers.items() if k.lower()=='content-disposition')
  out=Path('evidence/v02');(out/'v25-downloaded-report.md').write_bytes(raw)
  foreign=[root,root+'/workspace',root+'/data',root+'/files/report.md']
  for path in foreign:
   status,body,_=b.call(path,binary=True);assert status==404 and b'MVP-' not in body
  status,body,_=b.call(root+'/turns/'+view['turns'][-1]['id']+'/cancel',{});assert status==404
  for path in ('/conversation/drafts','/conversation/products','/conversation/conversations','/requests'):
   status,body,_=b.call(path);assert status==200 and body==[]
  status,data,_=a.call(root+'/data');assert status==200 and data['unknown_model_results']==0 and data['model_calls']==9
  status,pending,_=a.call('/requests');assert status==200 and pending==[]
  report={'passed':True,'server_origin':origin,'scope':'actual HTTP BFF sessions and binary download; browser download event callback unavailable','two_accounts_isolated':True,'console_admin_has_no_content_bypass':True,'foreign_download_and_cancel_denied':True,'report_bytes':len(raw),'report_sha256':hashlib.sha256(raw).hexdigest(),'confirmed_model_calls':data['model_calls'],'pending_submissions':0}
  (out/'v25-http-release.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');print(json.dumps(report))
 finally:
  a.call('/logout',{});b.call('/logout',{})

if __name__=='__main__':main()
