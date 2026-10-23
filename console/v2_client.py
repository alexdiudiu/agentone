"""Explicit owner-bound product client. No admin-content bypass or default identity."""
import json,re
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler
from .accounts import Principal

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class OwnerClient:
    def __init__(self,credentials,transport=None):
        self.credentials=Path(credentials);self.transport=transport or self._transport
    @staticmethod
    def _transport(path,method,payload,headers):
        request=Request('http://127.0.0.1:18100'+path,method=method,headers=headers,data=None if payload is None else json.dumps(payload,allow_nan=False,separators=(',',':')).encode())
        with build_opener(ProxyHandler({}),NoRedirect()).open(request,timeout=12) as response:
            raw=response.read(262145)
            if len(raw)>262144:raise ValueError('Response too large')
            return json.loads(raw)
    def call(self,principal,path,method='GET',payload=None,key=None):
        if not isinstance(principal,Principal):raise PermissionError('Explicit principal required')
        if not (path.startswith('/agentone/v1/') or path.startswith('/api/v1/')) or any(x in path for x in ('..','?','#','://','\\','%')):raise ValueError('Invalid product route')
        if not re.fullmatch(r'[/A-Za-z0-9_.-]+',path):raise ValueError('Invalid product route')
        if method not in {'GET','POST','DELETE'}:raise ValueError('Invalid method')
        if payload is not None and not isinstance(payload,dict):raise ValueError('Invalid payload')
        if payload and set(payload)&{'owner','user_id','token','role','trusted'}:raise ValueError('Identity cannot be supplied in payload')
        config=json.loads(self.credentials.read_text());record=config.get(principal.owner)
        # A Console admin uses an ordinary scoped Provider identity for content.
        if not record or record.get('role')!='user' or not isinstance(record.get('token'),str) or len(record['token'])<32:raise PermissionError('No scoped provider identity')
        headers={'Authorization':'Bearer '+record['token']}
        if payload is not None:headers['Content-Type']='application/json'
        if key:
            if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',key):raise ValueError('Invalid request key')
            headers['Idempotency-Key']=key
        return self.transport(path,method,payload,headers)
