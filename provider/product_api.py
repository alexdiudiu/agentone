"""Owner-scoped private publishing API, separate from legacy operator resource APIs."""
import functools
from typing import Literal
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import Field
from .agent_api import Strict, Version, Invoke
from .agent_domain import Missing, Quota
from .db import Conflict
from .products import Products, Denied

class Register(Version):
    name: str = Field(min_length=1, max_length=80, pattern=r'.*\S.*')

class Publish(Strict):
    runtime_kind: Literal['vm','microvm','auto','container'] = 'vm'
    timeout_seconds: int = Field(default=180, ge=1, le=300, strict=True)
    memory_operations: list[Literal['get','put','delete']] = Field(default_factory=list, max_length=3)
    mcp_tools: list[Literal['runtime_info','workspace_rules']] = Field(default_factory=list, max_length=2)
    model: bool = Field(default=False, strict=True)


class UploadCSV(Strict):
    expected_workspace_revision: int = Field(ge=0, strict=True)
    csv_text: str = Field(min_length=1, max_length=12000)


def make_router(store, authenticate, detail):
    router = APIRouter(prefix='/agentone/v1', tags=['Private Agent products'])
    products = Products(store)
    def guarded(fn):
        @functools.wraps(fn)
        def call(*args, **kwargs):
            try:return fn(*args, **kwargs)
            except Denied:raise HTTPException(403,'Permission not granted')
            except Missing:raise HTTPException(404,'Resource not found')
            except Conflict as e:raise HTTPException(409,str(e))
            except (ValueError,Quota) as e:raise HTTPException(422,str(e))
        return call

    @router.get('/products')
    def listing(who=Depends(authenticate)):return products.list(who['id'])

    @router.post('/products',status_code=201)
    @guarded
    def register(payload:Register,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key',min_length=1,max_length=128)):
        data=payload.model_dump();data.pop('protocol')
        return products.register(who['id'],data,key)

    @router.post('/products/{ref}/publications',status_code=201)
    @guarded
    def publish(ref:str,payload:Publish,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key',min_length=1,max_length=128)):
        return products.publish(who['id'],ref,payload.model_dump(),key)

    @router.get('/publications')
    def publications(who=Depends(authenticate)):return products.publications(who['id'])

    @router.get('/publications/{ref}')
    @guarded
    def publication(ref:str,who=Depends(authenticate)):return products.get(who['id'],ref)

    @router.post('/publications/{ref}/csv')
    @guarded
    def upload_csv(ref:str,payload:UploadCSV,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key',min_length=1,max_length=128)):
        return products.upload_csv(who['id'],ref,payload.model_dump(),key)

    @router.post('/publications/{ref}/executions',status_code=202)
    @guarded
    def invoke(ref:str,payload:Invoke,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key',min_length=1,max_length=128)):
        if payload.session_id is not None:raise ValueError('Publication session is server-owned')
        return detail(products.submit(who['id'],ref,payload.model_dump(exclude={'session_id'}),key),who)

    @router.get('/publications/{ref}/executions/{eid}')
    @guarded
    def execution(ref:str,eid:str,who=Depends(authenticate)):
        products.checked(who['id'],ref,eid)
        return detail(eid,who)

    @router.post('/publications/{ref}/executions/{eid}/cancel')
    @guarded
    def cancel(ref:str,eid:str,who=Depends(authenticate)):
        with store.tx() as con:
            from .products import require
            require(con,who['id'],'invoke')
        products.checked(who['id'],ref,eid)
        store.cancel(eid)
        return detail(eid,who)

    return router
