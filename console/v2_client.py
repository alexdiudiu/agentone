"""Explicit owner-bound product client. No admin-content bypass or default identity."""
import json,re
from urllib.error import HTTPError,URLError
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler
from .accounts import Principal

class UpstreamError(Exception):
    def __init__(self,status):
        self.status=status
        super().__init__("Resource service request failed")

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

class OwnerClient:
    def __init__(self,credentials,transport=None,*,provider_origin="http://127.0.0.1:18100"):
        if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]{1,5}",provider_origin):raise ValueError("Explicit loopback provider required")
        if not 1<=int(provider_origin.rsplit(":",1)[1])<=65535:raise ValueError("Invalid provider port")
        self.provider_origin=provider_origin
        self.credentials=Path(credentials);self.transport=transport or self._transport
    def _transport(self,path,method,payload,headers):
        request=Request(self.provider_origin+path,method=method,headers=headers,data=None if payload is None else json.dumps(payload,allow_nan=False,separators=(',',':')).encode())
        with build_opener(ProxyHandler({}),NoRedirect()).open(request,timeout=12) as response:
            raw=response.read(262145)
            if len(raw)>262144:raise ValueError('Response too large')
            return raw if headers.get('Accept')=='application/octet-stream' else json.loads(raw)
    def call(self,principal,path,method='GET',payload=None,key=None,*,binary=False):
        if not isinstance(principal,Principal):raise PermissionError('Explicit principal required')
        route,separator,query=path.partition('?')
        if separator and not (route.startswith('/agentone/v2/conversations/') and re.fullmatch(r'after_seq=[0-9]{1,12}',query)):raise ValueError('Invalid product query')
        if not route.startswith(('/agentone/v1/','/agentone/v2/','/api/v1/')) or any(x in route for x in ('..','#','://','\\','%')):raise ValueError('Invalid product route')
        if not re.fullmatch(r'[/A-Za-z0-9_.-]+',route):raise ValueError('Invalid product route')
        if method not in {'GET','POST','DELETE'}:raise ValueError('Invalid method')
        if payload is not None and not isinstance(payload,dict):raise ValueError('Invalid payload')
        if payload and set(payload)&{'owner','user_id','token','role','trusted'}:raise ValueError('Identity cannot be supplied in payload')
        config=json.loads(self.credentials.read_text());record=config.get(principal.owner)
        # A Console admin uses an ordinary scoped Provider identity for content.
        if not record or record.get('role')!='user' or not isinstance(record.get('token'),str) or len(record['token'])<32:raise PermissionError('No scoped provider identity')
        headers={'Authorization':'Bearer '+record['token']}
        if binary:headers['Accept']='application/octet-stream'
        if payload is not None:headers['Content-Type']='application/json'
        if key:
            if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',key):raise ValueError('Invalid request key')
            headers['Idempotency-Key']=key
        try:return self.transport(path,method,payload,headers)
        except HTTPError as e:raise UpstreamError(503 if e.code==401 else e.code) from None
        except (URLError,TimeoutError,ConnectionError,OSError):raise UpstreamError(503) from None
