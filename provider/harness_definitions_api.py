"""Explicit owner-scoped reusable Harness applications, not an execution endpoint."""
import functools
from fastapi import APIRouter,Depends,Header,HTTPException
from pydantic import Field
from .agent_api import Strict
from .conversation_api import DraftInput
from .agent_domain import Missing,Quota
from .db import Conflict
from .products import Denied
from .harness_contract import CatalogChanged
from .harness_definitions import HarnessDefinitions


class Definition(Strict):
    name:str=Field(min_length=1,max_length=80)
    description:str=Field(default='',max_length=512)
    body:DraftInput
class Update(Definition):
    expected_revision:int=Field(ge=0,lt=2**63-1,strict=True)
class Revision(Strict):
    expected_revision:int=Field(ge=0,lt=2**63-1,strict=True)
class Instantiate(Strict):
    name:str=Field(min_length=1,max_length=80)


def make_router(store,authenticate):
    router=APIRouter(prefix='/agentone/v4/harness-definitions',tags=['Reusable private Harness applications'])
    definitions=HarnessDefinitions(store)
    def guarded(fn):
        @functools.wraps(fn)
        def invoke(*args,**kwargs):
            try:return fn(*args,**kwargs)
            except Denied:raise HTTPException(403,'Harness application permission not granted')
            except Missing:raise HTTPException(404,'Harness application resource not found')
            except (Conflict,CatalogChanged) as error:raise HTTPException(409,str(error))
            except Quota as error:raise HTTPException(429,str(error))
            except (ValueError,UnicodeError) as error:raise HTTPException(422,str(error))
        return invoke
    @router.get('')
    @guarded
    def listing(who=Depends(authenticate)):return definitions.listing(who['id'])
    @router.post('',status_code=201)
    @guarded
    def create(payload:Definition,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return definitions.create(who['id'],payload.model_dump(exclude_none=True),key)
    @router.get('/versions/{ref}')
    @guarded
    def version(ref:str,who=Depends(authenticate)):return definitions.version(who['id'],ref)
    @router.post('/versions/{ref}/instances',status_code=201)
    @guarded
    def instantiate(ref:str,payload:Instantiate,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return definitions.instantiate(who['id'],ref,payload.name,key)
    @router.get('/{ref}')
    @guarded
    def get(ref:str,who=Depends(authenticate)):return definitions.get(who['id'],ref)
    @router.post('/{ref}/updates')
    @guarded
    def update(ref:str,payload:Update,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        data=payload.model_dump(exclude_none=True);expected=data.pop('expected_revision')
        return definitions.update(who['id'],ref,expected,data,key)
    @router.get('/{ref}/versions')
    @guarded
    def versions(ref:str,who=Depends(authenticate)):return definitions.versions(who['id'],ref)
    @router.post('/{ref}/versions',status_code=201)
    @guarded
    def publish(ref:str,payload:Revision,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return definitions.publish(who['id'],ref,payload.expected_revision,key)
    @router.post('/{ref}/archive')
    @guarded
    def archive(ref:str,payload:Revision,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return definitions.archive(who['id'],ref,payload.expected_revision,key)
    return router
