"""Authenticated control-plane editing. Execution identity cannot be supplied here."""
import functools
from typing import Any, Literal
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import Field
from .agent_api import Strict
from .agent_domain import Missing, Quota
from .db import Conflict
from .long_memory import LongMemory
from .products import Denied
from .memory_forget import LedgerUnavailable

class Empty(Strict):pass
class Update(Strict):
    expected_revision:int=Field(ge=0,lt=2**63-1,strict=True)
    value:Any=Field(...)
class Action(Strict):
    action:Literal['create','put','delete']
    record_key:str|None=None
    expected_revision:int|None=Field(default=None,ge=0,lt=2**63-1,strict=True)
    value:Any=None
class Lookup(Strict):
    record_key:str
    view:Literal['record','provenance','forget-preview']='record'
class Delete(Strict):
    expected_revision:int=Field(ge=0,lt=2**63-1,strict=True)


def make_router(store,authenticate):
    router=APIRouter(prefix='/agentone/v3/agents/{agent_id}/long-memory',tags=['Explicit long-term Memory'])
    memory=LongMemory(store)
    from .memory_governance import MemoryGovernance
    governance=MemoryGovernance(store)
    def guarded(fn):
        @functools.wraps(fn)
        def call(*args,**kwargs):
            try:return fn(*args,**kwargs)
            except Denied:raise HTTPException(403,'Memory permission not granted')
            except Missing:raise HTTPException(404,'Memory resource not found')
            except LedgerUnavailable:raise HTTPException(503,'Memory deletion ledger unavailable; request outcome requires confirmation')
            except Conflict as error:raise HTTPException(409,str(error))
            except Quota as error:raise HTTPException(429,str(error))
            except ValueError as error:raise HTTPException(422,str(error))
        return call
    @router.post('')
    @guarded
    def create(agent_id:str,payload:Empty,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return memory.create(who['id'],agent_id,key)
    @router.get('')
    @guarded
    def info(agent_id:str,who=Depends(authenticate)):
        result=memory.info(who['id'],agent_id)
        with store.tx() as con:can_write=bool(con.execute('SELECT 1 FROM owner_grants WHERE owner=? AND permission=?',(who['id'],'memory:write')).fetchone())
        return result|{'can_write':can_write}
    @router.post('/actions')
    @guarded
    def action(agent_id:str,payload:Action,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        fields=payload.model_fields_set
        if payload.action=='create':
            if fields!={'action'}:raise ValueError('Invalid namespace creation fields')
            return memory.create(who['id'],agent_id,key)
        required={'action','record_key','expected_revision'}|({'value'} if payload.action=='put' else set())
        if fields!=required or payload.record_key is None or payload.expected_revision is None:raise ValueError('Invalid Memory mutation fields')
        if payload.action=='put':return memory.put(who['id'],agent_id,payload.record_key,payload.value,payload.expected_revision,key)
        return memory.delete(who['id'],agent_id,payload.record_key,payload.expected_revision,key)
    @router.post('/lookup')
    @guarded
    def lookup(agent_id:str,payload:Lookup,who=Depends(authenticate)):
        if payload.view=='record':return memory.get(who['id'],agent_id,payload.record_key)
        if payload.view=='provenance':return governance.provenance(who['id'],agent_id,payload.record_key)
        return governance.forget_preview(who['id'],agent_id,payload.record_key)
    @router.get('/records')
    @guarded
    def listing(agent_id:str,after:str='',limit:int=Query(default=32,ge=1,le=100),include_deleted:bool=False,who=Depends(authenticate)):
        return memory.listing(who['id'],agent_id,after=after,limit=limit,include_deleted=include_deleted)
    @router.get('/records/{record_key}')
    @guarded
    def get(agent_id:str,record_key:str,who=Depends(authenticate)):return memory.get(who['id'],agent_id,record_key)
    @router.put('/records/{record_key}')
    @guarded
    def put(agent_id:str,record_key:str,payload:Update,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return memory.put(who['id'],agent_id,record_key,payload.value,payload.expected_revision,key)
    @router.post('/records/{record_key}/delete')
    @guarded
    def delete(agent_id:str,record_key:str,payload:Delete,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return memory.delete(who['id'],agent_id,record_key,payload.expected_revision,key)
    @router.get('/records/{record_key}/provenance')
    @guarded
    def provenance(agent_id:str,record_key:str,who=Depends(authenticate)):
        return governance.provenance(who['id'],agent_id,record_key)
    @router.get('/records/{record_key}/forget-preview')
    @guarded
    def forget_preview(agent_id:str,record_key:str,who=Depends(authenticate)):
        return governance.forget_preview(who['id'],agent_id,record_key)
    return router
