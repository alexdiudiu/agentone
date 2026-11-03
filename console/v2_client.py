"""Explicit owner-bound product client. No admin-content bypass or default identity."""
import json,re
from urllib.error import HTTPError,URLError
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler
from .accounts import Principal

class UpstreamError(Exception):
    def __init__(self,status,code=None):
        self.status=status
        self.code=code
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
        memory_query=bool(re.fullmatch(r'/agentone/v3/agents/agent-[A-Za-z0-9_-]{1,71}/long-memory/records',route) and re.fullmatch(r'after=[A-Za-z0-9_.-]{0,64}&limit=(?:[1-9]|[1-9][0-9]|100)&include_deleted=(?:true|false)',query))
        endpoint_query=method=='GET' and payload is None and key is None and bool(re.fullmatch(r'/agentone/v4/endpoints/[A-Za-z0-9_-]{1,80}/conversations/[A-Za-z0-9_-]{1,80}',route) and re.fullmatch(r'after_seq=[0-9]{1,12}',query))
        related_query=method=='GET' and payload is None and key is None and bool(re.fullmatch(r'/agentone/v4/deployments/[A-Za-z0-9_-]{1,80}/conversations',route) and re.fullmatch(r'before=[1-9][0-9]{0,18}',query) and int(query.split('=')[1])<2**63)
        if separator and not related_query and not endpoint_query and not memory_query and not (route.startswith('/agentone/v2/conversations/') and re.fullmatch(r'after_seq=[0-9]{1,12}',query)):raise ValueError('Invalid product query')
        memory_route=bool(re.fullmatch(r'/agentone/v3/agents/agent-[A-Za-z0-9_-]{1,71}/long-memory(?:/records(?:/[A-Za-z0-9_.-]{1,64}(?:/(?:provenance|forget-preview))?)?)?',route))
        memory_action=bool(re.fullmatch(r'/agentone/v3/agents/agent-[A-Za-z0-9_-]{1,71}/long-memory/(?:actions|lookup)',route)) and method=='POST' and payload is not None
        memory_read=memory_route and method=='GET' and payload is None and key is None
        definition_root=r'/agentone/v4/harness-definitions'
        definition_id=r'[A-Za-z0-9_-]{1,80}'
        definition_read=method=='GET' and payload is None and key is None and bool(re.fullmatch(definition_root+rf'(?:/{definition_id}(?:/versions)?|/versions/{definition_id})?',route))
        definition_write=method=='POST' and payload is not None and key is not None and bool(re.fullmatch(definition_root+rf'(?:/{definition_id}/(?:updates|versions|archive)|/versions/{definition_id}/instances)?',route))
        deployment_read=method=='GET' and payload is None and key is None and bool(re.fullmatch(rf'/agentone/v4/(?:deployments(?:/{definition_id}(?:/(?:generations|conversations))?)?|endpoints/{definition_id}/conversations/{definition_id})',route))
        deployment_write=method=='POST' and payload is not None and key is not None and bool(re.fullmatch(rf'/agentone/v4/(?:deployments(?:/{definition_id}/(?:targets|status))?|endpoints/{definition_id}/conversations(?:/{definition_id}/turns)?)',route))
        skill_read=method=='GET' and payload is None and key is None and not separator and bool(re.fullmatch(rf'/agentone/v4/skills(?:/{definition_id}(?:/versions)?|/versions/{definition_id}(?:/document)?)?',route))
        skill_write=method=='POST' and payload is not None and key is not None and not separator and bool(re.fullmatch(rf'/agentone/v4/skills(?:/{definition_id}/(?:updates|versions|archive)|/versions/{definition_id}/revoke)?',route))
        knowledge_read=method=='GET' and payload is None and key is None and not separator and bool(re.fullmatch(rf'/agentone/v4/knowledge(?:/{definition_id}|/versions/{definition_id})?',route))
        knowledge_write=method=='POST' and payload is not None and key is not None and not separator and bool(re.fullmatch(rf'/agentone/v4/knowledge(?:/search|/{definition_id}/(?:versions|delete))?',route))
        if not (route.startswith(('/agentone/v1/','/agentone/v2/','/agentone/v3/platform/','/agentone/v3/harness/','/api/v1/')) or memory_read or memory_action or definition_read or definition_write or deployment_read or deployment_write or skill_read or skill_write or knowledge_read or knowledge_write) or any(x in route for x in ('#','://','\\','%')):raise ValueError('Invalid product route')
        if '..' in route and not memory_read or any(part in ('.','..') for part in route.split('/')):raise ValueError('Invalid product route')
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
        except HTTPError as e:
            code=None
            try:
                detail=json.loads(e.read(4097)).get('detail')
                if type(detail) is dict and detail.get('code') in ('RESOURCE_BUDGET_EXCEEDED','MEMORY_NAMESPACE_REQUIRED'):code=detail['code']
            except (ValueError,TypeError,AttributeError):pass
            raise UpstreamError(503 if e.code==401 else e.code,code) from None
        except (URLError,TimeoutError,ConnectionError,OSError):raise UpstreamError(503) from None
