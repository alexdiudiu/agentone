"""Read-only owner-scoped bridge for long-term Memory and deletion impact."""
from fastapi import APIRouter, Depends, HTTPException, Path, Header, Query
from .v2_client import UpstreamError
from .memory_journal import MemoryJournal
from pydantic import BaseModel,ConfigDict
from typing import Any,Literal
import json,re

class Body(BaseModel):
    model_config=ConfigDict(extra="forbid")
    action:Literal["create","put","delete"]
    record_key:str|None=None
    expected_revision:Any=None
    value:Any=None

class Lookup(BaseModel):
    model_config=ConfigDict(extra="forbid")
    record_key:str
    view:Literal["record","provenance","forget-preview"]="record"


def make_router(client,authenticate,accounts):
    router=APIRouter(prefix='/console/v2/api/long-memory');journal=MemoryJournal(accounts)
    def call(who,agent_id,suffix='',method='GET',body=None,key=None):
        if client is None:raise HTTPException(503,'尚未配置资源连接')
        try:return client.call(who,'/agentone/v3/agents/'+agent_id+'/long-memory'+suffix,method,body,key)
        except UpstreamError as error:
            messages={403:'未获此长期记忆操作授权',404:'Agent 或长期记忆不存在',409:'记忆版本已变化，请读取当前版本后决定是否重做',429:'记忆数据配额已满',422:'记忆查询参数无效',503:'记忆服务暂不可用'}
            raise HTTPException(error.status if error.status in messages else 502,messages.get(error.status,'记忆服务响应失败'))
        except PermissionError:raise HTTPException(403,'没有有效资源身份')
        except (ValueError,TypeError,OSError):raise HTTPException(502,'记忆服务响应无效')
    @router.get('/requests')
    def pending(who=Depends(authenticate)):
        return {'requests':journal.pending(who),'owner_has_pending':journal.owner_pending(who)}
    @router.post('/requests/{key}/confirm')
    def confirm(key:str,who=Depends(authenticate)):
        agent,body=journal.get(who,key)
        try:return call(who,agent,'/actions','POST',body,key)
        except HTTPException as error:
            if error.status_code in (400,403,404,409,422,429):journal.ack(who,key)
            raise
    @router.post('/requests/{key}/ack')
    def acknowledge(key:str,who=Depends(authenticate)):
        journal.ack(who,key);return {'ok':True}
    @router.post('/{agent_id}/actions')
    def action(payload:Body,agent_id:str=Path(pattern=r'^agent-[a-zA-Z0-9_-]{1,71}$'),key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        body=payload.model_dump(exclude_unset=True)
        expected={'action'} if payload.action=='create' else {'action','record_key','expected_revision'}|({'value'} if payload.action=='put' else set())
        if set(body)!=expected:raise HTTPException(422,'记忆操作字段无效')
        if payload.action!='create':
            if type(payload.record_key) is not str or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}',payload.record_key) or type(payload.expected_revision) is not int or not 0<=payload.expected_revision<2**63-1:raise HTTPException(422,'记忆键或版本无效')
        try:
            if len(json.dumps(body,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode())>2048:raise ValueError()
        except (ValueError,TypeError):raise HTTPException(422,'记忆JSON超出限制')
        journal.reserve(who,key,agent_id,body)
        try:return call(who,agent_id,'/actions','POST',body,key)
        except HTTPException as error:
            if error.status_code in (400,403,404,409,422,429):journal.ack(who,key)
            raise
    @router.post('/{agent_id}/lookup')
    def lookup(payload:Lookup,agent_id:str=Path(pattern=r'^agent-[a-zA-Z0-9_-]{1,71}$'),who=Depends(authenticate)):
        result=call(who,agent_id,'/lookup','POST',payload.model_dump())
        if payload.view=='forget-preview':
            result=result|{'console_owner_has_pending':journal.owner_pending(who)}
            result['copy_categories']=result['copy_categories']+[{'kind':'console_pending_mutations','status':'pending_payload_until_ack' if journal.owner_pending(who) else 'no_current_owner_pending_payload','automatically_deleted_by_key_delete':False}]
        return result
    @router.get('/{agent_id}')
    def info(agent_id:str=Path(pattern=r'^agent-[a-zA-Z0-9_-]{1,71}$'),who=Depends(authenticate)):
        return call(who,agent_id)
    @router.get('/{agent_id}/records')
    def records(agent_id:str=Path(pattern=r'^agent-[a-zA-Z0-9_-]{1,71}$'),after:str=Query(default='',pattern=r'^[A-Za-z0-9_.-]{0,64}$'),limit:int=Query(default=32,ge=1,le=100),include_deleted:bool=False,who=Depends(authenticate)):
        return call(who,agent_id,'/records?after='+after+'&limit='+str(limit)+'&include_deleted='+str(include_deleted).lower())
    @router.get('/{agent_id}/records/{record_key}')
    def record(agent_id:str=Path(pattern=r'^agent-[a-zA-Z0-9_-]{1,71}$'),record_key:str=Path(pattern=r'^[A-Za-z0-9_.-]{1,64}$'),who=Depends(authenticate)):
        return call(who,agent_id,'/records/'+record_key)
    @router.get('/{agent_id}/records/{record_key}/provenance')
    def provenance(agent_id:str=Path(pattern=r'^agent-[a-zA-Z0-9_-]{1,71}$'),record_key:str=Path(pattern=r'^[A-Za-z0-9_.-]{1,64}$'),who=Depends(authenticate)):
        return call(who,agent_id,'/records/'+record_key+'/provenance')
    @router.get('/{agent_id}/records/{record_key}/forget-preview')
    def preview(agent_id:str=Path(pattern=r'^agent-[a-zA-Z0-9_-]{1,71}$'),record_key:str=Path(pattern=r'^[A-Za-z0-9_.-]{1,64}$'),who=Depends(authenticate)):
        return call(who,agent_id,'/records/'+record_key+'/forget-preview')
    return router
