"""Bounded private text resources. No URL fetching or document code execution."""
import functools
from fastapi import APIRouter,Depends,Header,HTTPException
from pydantic import Field
from .agent_api import Strict
from .agent_domain import Missing,Quota
from .db import Conflict
from .products import Denied
from .memory_forget import LedgerUnavailable
from .knowledge import Knowledge

class Document(Strict):
    title:str=Field(min_length=1,max_length=80,strict=True)
    text:str=Field(min_length=1,max_length=16000,strict=True)
class Revision(Strict):
    expected_revision:int=Field(ge=0,lt=2**63-1,strict=True)
class Update(Document,Revision):pass
class Search(Strict):
    version_ids:list[str]=Field(max_length=4)
    query:str=Field(min_length=1,max_length=256,strict=True)

def make_router(store,authenticate):
    router=APIRouter(prefix='/agentone/v4/knowledge',tags=['Private knowledge text resources'])
    domain=Knowledge(store)
    def guard(fn):
        @functools.wraps(fn)
        def call(*a,**kw):
            try:return fn(*a,**kw)
            except Denied:raise HTTPException(403,'Knowledge permission not granted')
            except Missing:raise HTTPException(404,'Knowledge resource not found')
            except LedgerUnavailable:raise HTTPException(503,'Knowledge deletion ledger unavailable')
            except Conflict as e:raise HTTPException(409,str(e))
            except Quota as e:raise HTTPException(429,str(e))
            except (ValueError,UnicodeError) as e:raise HTTPException(422,str(e))
        return call
    @router.get('')
    @guard
    def listing(who=Depends(authenticate)):return domain.listing(who['id'])
    @router.post('',status_code=201)
    @guard
    def create(payload:Document,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return domain.create(who['id'],payload.model_dump(),key)
    @router.post('/search')
    @guard
    def search(payload:Search,who=Depends(authenticate)):
        with store.tx() as con:
            from .products import require
            require(con,who['id'],'register')
            refs=domain.freeze(con,who['id'],payload.version_ids)
            return domain.search(con,who['id'],refs,payload.query)
    @router.get('/versions/{ref}')
    @guard
    def read(ref:str,who=Depends(authenticate)):return domain.read(who['id'],ref)
    @router.get('/{ref}')
    @guard
    def get(ref:str,who=Depends(authenticate)):return domain.get(who['id'],ref)
    @router.post('/{ref}/versions')
    @guard
    def update(ref:str,payload:Update,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        fields=payload.model_dump();expected=fields.pop('expected_revision')
        return domain.update(who['id'],ref,expected,fields,key)
    @router.post('/{ref}/delete')
    @guard
    def delete(ref:str,payload:Revision,key:str=Header(alias='Idempotency-Key'),who=Depends(authenticate)):
        return domain.delete(who['id'],ref,payload.expected_revision,key)
    return router
