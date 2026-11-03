"""Fixed owner-authenticated deployment and asynchronous endpoint routes."""
import functools
from fastapi import APIRouter,Depends,Header,HTTPException,Query
from pydantic import Field
from .agent_api import Strict
from .conversation_api import Empty,Turn
from .deployments import Deployments
from .agent_domain import Missing,Quota
from .db import Conflict
from .harness_contract import CatalogChanged
from .products import Denied

class Create(Strict):
    name:str=Field(min_length=1,max_length=80)
    publication_id:str=Field(min_length=1,max_length=80)
class Target(Strict):
    expected_revision:int=Field(ge=0,lt=2**63-1,strict=True)
    publication_id:str=Field(min_length=1,max_length=80)
class Status(Strict):
    expected_revision:int=Field(ge=0,lt=2**63-1,strict=True)
    enabled:bool=Field(strict=True)

def make_router(store,authenticate):
    router=APIRouter(prefix='/agentone/v4',tags=['Private deployment endpoints']);domain=Deployments(store)
    def guarded(fn):
        @functools.wraps(fn)
        def call(*args,**kwargs):
            try:return fn(*args,**kwargs)
            except Denied:raise HTTPException(403,'Deployment permission not granted')
            except Missing:raise HTTPException(404,'Deployment resource not found')
            except (Conflict,CatalogChanged) as error:raise HTTPException(409,str(error))
            except Quota as error:raise HTTPException(429,str(error))
            except ValueError as error:raise HTTPException(422,str(error))
        return call
    @router.get('/deployments')
    @guarded
    def listing(who=Depends(authenticate)):return domain.listing(who['id'])
    @router.post('/deployments',status_code=201)
    @guarded
    def create(payload:Create,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return domain.create(who['id'],payload.name,payload.publication_id,key)
    @router.get('/deployments/{ref}')
    @guarded
    def get(ref:str,who=Depends(authenticate)):return domain.get(who['id'],ref)
    @router.get('/deployments/{ref}/generations')
    @guarded
    def history(ref:str,who=Depends(authenticate)):return domain.history(who['id'],ref)
    @router.get('/deployments/{ref}/conversations')
    @guarded
    def related(ref:str,before:int|None=Query(default=None,ge=1,lt=2**63),who=Depends(authenticate)):
        from .runtime_relations import RuntimeRelations
        return RuntimeRelations(store).deployment_conversations(who['id'],ref,before=before)
    @router.post('/deployments/{ref}/targets')
    @guarded
    def switch(ref:str,payload:Target,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return domain.switch(who['id'],ref,payload.expected_revision,payload.publication_id,key)
    @router.post('/deployments/{ref}/status')
    @guarded
    def status(ref:str,payload:Status,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return domain.status(who['id'],ref,payload.expected_revision,payload.enabled,key)
    @router.post('/endpoints/{ref}/conversations',status_code=201)
    @guarded
    def conversation(ref:str,payload:Empty,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return domain.create_conversation(who['id'],ref,key)
    @router.get('/endpoints/{ref}/conversations/{cid}')
    @guarded
    def read(ref:str,cid:str,after_seq:int=Query(default=0,ge=0),who=Depends(authenticate)):return domain.conversation(who['id'],ref,cid,after_seq=after_seq)
    @router.post('/endpoints/{ref}/conversations/{cid}/turns',status_code=202)
    @guarded
    def submit(ref:str,cid:str,payload:Turn,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return domain.submit(who['id'],ref,cid,payload.model_dump(),key)
    return router
