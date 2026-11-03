"""Fixed conversation BFF routes plus durable original-request confirmation."""
import base64,hashlib,re
from pathlib import Path
from fastapi import APIRouter,Depends,HTTPException,Request,Response
from .request_journal import RequestJournal
from .v2_client import UpstreamError

ID=r'[A-Za-z0-9_-]{1,80}'
READ=[r'drafts',rf'drafts/{ID}',r'products',r'publications',r'capabilities',r'conversations',rf'publications/{ID}',rf'conversations/{ID}',rf'conversations/{ID}/workspace',rf'conversations/{ID}/data',rf'conversations/{ID}/turns/{ID}',rf'conversations/{ID}/files/[A-Za-z0-9][A-Za-z0-9_.-]{{0,63}}',rf'conversations/{ID}/turns/{ID}/artifacts/{ID}']
WRITE=[r'drafts',rf'drafts/{ID}',rf'drafts/{ID}/releases',rf'drafts/{ID}/versions',rf'drafts/{ID}/default',rf'products/{ID}/lifecycle',rf'products/{ID}/availability',rf'drafts/{ID}/lifecycle',rf'publications/{ID}/lifecycle',rf'conversations/{ID}/lifecycle',rf'conversations/{ID}/revoke',rf'conversations/{ID}/memory-delete',rf'conversations/{ID}/file-delete',r'products',rf'products/{ID}/publications',rf'publications/{ID}/status',rf'publications/{ID}/conversations',rf'conversations/{ID}/turns',rf'conversations/{ID}/csv',rf'conversations/{ID}/turns/{ID}/cancel']
READ += [r'harness-definitions',rf'harness-definitions/{ID}',rf'harness-definitions/{ID}/versions',rf'harness-definitions/versions/{ID}']
WRITE += [r'harness-definitions',rf'harness-definitions/{ID}/updates',rf'harness-definitions/{ID}/versions',rf'harness-definitions/{ID}/archive',rf'harness-definitions/versions/{ID}/instances']

READ += [rf'conversations/{ID}/turns/{ID}/runtime',rf'deployments/{ID}/conversations']
READ += [r'deployments',rf'deployments/{ID}',rf'deployments/{ID}/generations',rf'endpoints/{ID}/conversations/{ID}']
WRITE += [r'deployments',rf'deployments/{ID}/targets',rf'deployments/{ID}/status',rf'endpoints/{ID}/conversations',rf'endpoints/{ID}/conversations/{ID}/turns']
READ += [r'skills',rf'skills/{ID}',rf'skills/{ID}/versions',rf'skills/versions/{ID}',rf'skills/versions/{ID}/document']
WRITE += [r'skills',rf'skills/{ID}/updates',rf'skills/{ID}/versions',rf'skills/{ID}/archive',rf'skills/versions/{ID}/revoke']
READ += [r'knowledge',rf'knowledge/{ID}',rf'knowledge/versions/{ID}']
WRITE += [r'knowledge',r'knowledge/search',rf'knowledge/{ID}/versions',rf'knowledge/{ID}/delete']

def make_router(client,authenticate,accounts):
 router=APIRouter(prefix='/console/v2/api');journal=RequestJournal(accounts)
 def call(who,path,method='GET',body=None,key=None,binary=False):
  if client is None:raise HTTPException(503,'尚未配置资源连接')
  try:
   prefix='/agentone/v4/' if path.split('/')[0] in {'harness-definitions','deployments','endpoints','skills','knowledge'} else '/agentone/v2/'
   result=client.call(who,prefix+path,method,body,key,binary=binary)
   if method=='POST' and path.endswith('/lifecycle') and body.get('action')=='cleanup' and result.get('state')=='DONE':journal.scrub_conversation(who,path.split('/')[1])
   if method=='POST' and path.startswith('knowledge/') and path.endswith('/delete') and result.get('state')=='DELETED':journal.scrub_knowledge(who)
   return result
  except UpstreamError as e:
   messages={403:'当前身份未获权限或连接已撤销',404:'资源不存在或不属于当前身份',409:'资源忙、版本变化或请求键冲突，请检查原请求',422:'输入或配置未通过校验',429:'资源配额已满',503:'连接中断，提交结果待确认'}
   raise HTTPException(e.status if e.status in messages else 502,messages.get(e.status,'运行服务响应失败'))
  except PermissionError:raise HTTPException(403,'账户没有有效资源身份')
  except (OSError,ValueError,TypeError):raise HTTPException(502,'资源服务响应无效')
 @router.get('/requests')
 def pending(who=Depends(authenticate)):return journal.pending(who)
 @router.post('/requests/{key}/confirm')
 def confirm(key:str,who=Depends(authenticate)):
  path,body=journal.get(who,key)
  return call(who,path,'POST',body,key)
 @router.post('/requests/{key}/ack')
 def ack(key:str,who=Depends(authenticate)):
  journal.acknowledge(who,key);return {'ok':True}
 @router.get('/conversation-template/{name}')
 def template(name:str,who=Depends(authenticate)):
  files={'csv':'conversation_csv','model-csv':'model_csv'}
  if name not in files:raise HTTPException(404)
  return Response((Path(__file__).parent.parent/'examples'/files[name]/'agent.py').read_bytes(),media_type='text/plain')
 @router.get('/conversation/{path:path}')
 def read(path:str,request:Request,who=Depends(authenticate)):
  if '..' in path or not any(re.fullmatch(pattern,path) for pattern in READ):raise HTTPException(404)
  query=request.query_params
  if query:
   if re.fullmatch(rf'deployments/{ID}/conversations',path):
    if list(query.keys())!=['before'] or len(query.getlist('before'))!=1 or not re.fullmatch(r'[1-9][0-9]{0,18}',query['before']) or int(query['before'])>=2**63:raise HTTPException(422,'会话游标无效')
    path+='?before='+query['before']
   else:
    if not re.fullmatch(rf'(?:conversations/{ID}|endpoints/{ID}/conversations/{ID})',path) or list(query.keys())!=['after_seq'] or len(query.getlist('after_seq'))!=1 or not re.fullmatch(r'[0-9]{1,12}',query['after_seq']):raise HTTPException(422,'消息游标无效')
    path+='?after_seq='+query['after_seq']
  binary='/files/' in path or '/artifacts/' in path
  result=call(who,path,binary=binary)
  if binary:
   if not isinstance(result,bytes) or len(result)>131072:raise HTTPException(502,'文件响应无效')
   return Response(result,media_type='text/plain',headers={'Content-Disposition':'attachment; filename="'+path.rsplit('/',1)[1]+'"'})
  return result
 @router.post('/conversation/{path:path}')
 async def write(path:str,request:Request,who=Depends(authenticate)):
  if '..' in path or request.query_params or not any(re.fullmatch(pattern,path) for pattern in WRITE):raise HTTPException(404)
  try:body=await request.json()
  except ValueError:raise HTTPException(422,'请求格式无效')
  if not isinstance(body,dict) or set(body)&{'owner','user_id','token','role','trusted'}:raise HTTPException(422,'请求字段无效')
  if path=='products':
   try:source=base64.b64decode(body['source_b64'],validate=True);source.decode('utf-8')
   except (KeyError,ValueError,UnicodeError):raise HTTPException(422,'源码必须为UTF-8 Python')
   if not 0<len(source)<=30000 or b'\0' in source:raise HTTPException(422,'源码大小或内容无效')
   body=body|{'sha256':hashlib.sha256(source).hexdigest()}
  if path.endswith('/cancel'):return call(who,path,'POST',body)
  key=request.headers.get('idempotency-key','');journal.reserve(who,key,path,body)
  try:return call(who,path,'POST',body,key)
  except HTTPException as e:
   # Definite validation/auth failures cannot have admitted a new mutation.
   # Unknown transport/server outcomes keep their original key in the journal.
   if e.status_code in (400,403,404,409,422,429):journal.acknowledge(who,key)
   raise
 return router
