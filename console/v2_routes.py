"""Owner-bound V2 product routes, using the unchanged Provider v1 contracts."""
import base64,hashlib,json,re
from pathlib import Path
from typing import Literal
from fastapi import APIRouter,Depends,Header,HTTPException,Request,Response
from pydantic import BaseModel,ConfigDict,Field
from .v2_client import UpstreamError

class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid')
class Register(Strict):
    name:str=Field(min_length=1,max_length=80,pattern=r'.*\S.*')
    source_b64:str=Field(min_length=1,max_length=40000)
    dependency_profile:Literal['stdlib-v1','langgraph-v1']='stdlib-v1'
class Publish(Strict):
    runtime_kind:Literal['vm','microvm','auto','container']='vm'
    timeout_seconds:int=Field(default=180,ge=1,le=300,strict=True)
    memory_operations:list[Literal['get','put','delete']]=Field(default_factory=list,max_length=3)
    mcp_tools:list[Literal['runtime_info','workspace_rules']]=Field(default_factory=list,max_length=2)
    model:bool=Field(default=False,strict=True)
class Invoke(Strict):
    expected_workspace_revision:int=Field(ge=0,strict=True)
    input:dict=Field(default_factory=dict,max_length=64)
class CSV(Strict):
    expected_workspace_revision:int=Field(ge=0,strict=True)
    csv_text:str=Field(min_length=1,max_length=12000)

def ref(value):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',value):raise HTTPException(404,'Resource not found')
    return value

def filename(value):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}',value) or '..' in value:raise HTTPException(404,'File not found')
    return value

def request_key(request):
    key=request.headers.get('idempotency-key','')
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',key):raise HTTPException(422,'Idempotency key required')
    return key

def make_router(client,authenticate):
    router=APIRouter(prefix='/console/v2/api')
    def call(who,path,method='GET',payload=None,key=None,*,binary=False):
        if client is None:raise HTTPException(503,'Resource connection not configured')
        try:return client.call(who,path,method,payload,key,binary=binary)
        except UpstreamError as e:
            messages={400:'参数无效',403:'当前身份未获此操作权限',404:'资源不存在或不属于当前身份',409:'资源忙、版本变化或请求键冲突，请确认原请求',422:'输入或资源配置未通过校验',429:'资源配额已满',503:'连接中断，提交结果可能未知；请保留原请求键确认'}
            raise HTTPException(e.status if e.status in messages else 502,messages.get(e.status,'运行服务暂不可用'))
        except PermissionError:raise HTTPException(403,'当前账户未绑定有效的资源身份')
        except (OSError,ValueError,TypeError):raise HTTPException(502,'资源服务响应无效')
    def publication(who,pub):
        return call(who,'/agentone/v1/publications/'+ref(pub))
    def execution(who,pub,eid):
        return call(who,'/agentone/v1/publications/'+ref(pub)+'/executions/'+ref(eid))
    def summary(d):
        return {k:d.get(k) for k in ('id','state','created_at','updated_at')}|{'error':'运行失败，请查看阶段记录或联系维护者' if d.get('state')=='FAILED' else None,'leases':[{'state':x['state']} for x in d.get('leases',[])]}
    @router.get('/products')
    def listing(who=Depends(authenticate)):
        return {'products':call(who,'/agentone/v1/products'),'publications':call(who,'/agentone/v1/publications')}
    @router.get('/capabilities')
    def capabilities(who=Depends(authenticate)):
        return {'runtimes':call(who,'/api/v1/runtime-capabilities'),'protocol':'agentone-python-v1','conversation_supported':False}
    @router.get('/templates/{name}')
    def template(name:Literal['stdlib-v1','langgraph-v1','csv-report'],who=Depends(authenticate)):
        return Response((Path(__file__).parent/'templates'/(name+'.py')).read_bytes(),media_type='text/plain',headers={'Content-Disposition':'attachment; filename="agent.py"'})
    @router.post('/products',status_code=201)
    def register(payload:Register,request:Request,who=Depends(authenticate)):
        try:source=base64.b64decode(payload.source_b64,validate=True);source.decode('utf-8')
        except (ValueError,UnicodeError):raise HTTPException(422,'源码必须为UTF-8 Python文件')
        if not 0<len(source)<=30000 or b'\0' in source:raise HTTPException(422,'源码大小或内容无效')
        body=payload.model_dump()|{'sha256':hashlib.sha256(source).hexdigest()}
        return call(who,'/agentone/v1/products','POST',body,request_key(request))
    @router.post('/products/{product}/publications',status_code=201)
    def publish(product:str,payload:Publish,request:Request,who=Depends(authenticate)):
        return call(who,'/agentone/v1/products/'+ref(product)+'/publications','POST',payload.model_dump(),request_key(request))
    @router.get('/publications/{pub}')
    def detail(pub:str,who=Depends(authenticate)):
        d=publication(who,pub)
        result={k:d.get(k) for k in ('id','name','product_id','version_id','sha256','workspace_id','session_id','memory_id','policy','created_at','executions')}
        result['workspace']={k:d['workspace'][k] for k in ('id','revision','size','busy')}
        result['workspace']['files']=[{'name':n,'bytes':len(base64.b64decode(v,validate=True))} for n,v in d['workspace']['files'].items()]
        result['memory']={k:d['memory'].get(k) for k in ('id','document_count','bytes','state')} if d['memory'] else None
        return result
    @router.get('/publications/{pub}/files/{name}')
    def download_file(pub:str,name:str,who=Depends(authenticate)):
        name=filename(name);d=publication(who,pub);encoded=d['workspace']['files'].get(name)
        if encoded is None:raise HTTPException(404,'File not found')
        try:raw=base64.b64decode(encoded,validate=True)
        except ValueError:raise HTTPException(502,'Invalid file')
        if len(raw)>32000:raise HTTPException(413,'File exceeds limit')
        return Response(raw,media_type='text/plain; charset=utf-8',headers={'Content-Disposition':'attachment; filename="'+name+'"'})
    @router.post('/publications/{pub}/csv')
    def upload_csv(pub:str,payload:CSV,request:Request,who=Depends(authenticate)):
        if len(payload.csv_text.encode())>12000 or '\0' in payload.csv_text:raise HTTPException(422,'CSV超过字节上限或包含NUL')
        return call(who,'/agentone/v1/publications/'+ref(pub)+'/csv','POST',payload.model_dump(),request_key(request))
    @router.get('/publications/{pub}/session')
    def session(pub:str,who=Depends(authenticate)):
        d=publication(who,pub);s=call(who,'/agentone/v1/sessions/'+ref(d['session_id']))
        return {k:s[k] for k in ('id','name','state','workspace_id','executions')}
    @router.get('/publications/{pub}/memory')
    def memory(pub:str,who=Depends(authenticate)):
        d=publication(who,pub)
        if not d['memory_id']:return {'memory':None}
        m=call(who,'/agentone/v1/memory-namespaces/'+ref(d['memory_id']))
        return {'memory':{k:m[k] for k in ('id','name','state','document_count','bytes')},'events':call(who,'/agentone/v1/memory-namespaces/'+ref(d['memory_id'])+'/events')}
    @router.post('/publications/{pub}/executions',status_code=202)
    def invoke(pub:str,payload:Invoke,request:Request,who=Depends(authenticate)):
        return summary(call(who,'/agentone/v1/publications/'+ref(pub)+'/executions','POST',payload.model_dump(),request_key(request)))
    @router.get('/publications/{pub}/executions/{eid}')
    def execution_detail(pub:str,eid:str,who=Depends(authenticate)):
        d=execution(who,pub,eid);events=call(who,'/api/v1/executions/'+ref(eid)+'/events');artifacts=call(who,'/api/v1/executions/'+ref(eid)+'/artifacts')
        public=[]
        for event in events:
            item={k:event.get(k) for k in ('seq','kind','created_at')}
            if event['kind']=='CAPABILITY_CALL':
                try:
                    info=json.loads(event['detail']);item['call']={k:str(info[k])[:80] for k in ('op','status') if k in info}
                except (ValueError,TypeError):pass
            public.append(item)
        return summary(d)|{'events':public,'artifacts':[{k:x[k] for k in ('id','name','size','sha256')} for x in artifacts]}
    @router.post('/publications/{pub}/executions/{eid}/cancel')
    def cancel(pub:str,eid:str,who=Depends(authenticate)):
        return summary(call(who,'/agentone/v1/publications/'+ref(pub)+'/executions/'+ref(eid)+'/cancel','POST',{}))
    @router.get('/publications/{pub}/executions/{eid}/artifacts/{aid}')
    def artifact(pub:str,eid:str,aid:str,who=Depends(authenticate)):
        execution(who,pub,eid)
        artifacts=call(who,'/api/v1/executions/'+ref(eid)+'/artifacts');a=next((x for x in artifacts if x['id']==aid),None)
        if not a:raise HTTPException(404,'Artifact not found')
        if a['size']>131072:raise HTTPException(413,'Artifact exceeds limit')
        raw=call(who,'/api/v1/artifacts/'+ref(aid)+'/download',binary=True)
        if not isinstance(raw,bytes) or len(raw)>131072 or len(raw)!=a['size'] or hashlib.sha256(raw).hexdigest()!=a['sha256']:raise HTTPException(502,'Artifact checksum mismatch')
        name=filename(a['name'])
        return Response(raw,media_type='text/plain; charset=utf-8',headers={'Content-Disposition':'attachment; filename="'+name+'"'})
    return router
