"""Authenticated discovery and side-effect-free declaration preview."""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from .agent_api import Strict
from .harness_contract import CatalogChanged, catalog, compile_manifest
from .products import Denied, require
from .db import Conflict
from .agent_domain import Missing


class Selection(Strict):
    capability_id: str = Field(min_length=1, max_length=64)
    implementation_id: str = Field(min_length=1, max_length=80)
    operations: list[str] = Field(min_length=1, max_length=8)


class Declaration(Strict):
    harness_id: str = Field(min_length=1, max_length=80)
    protocol: str = Field(min_length=1, max_length=80)
    dependency_profile: str = Field(min_length=1, max_length=80)
    catalog_sha256: str = Field(pattern=r'^sha256:[0-9a-f]{64}$')
    capabilities: list[Selection] = Field(max_length=8)


class BrowserPolicy(Strict):
    allowed_hosts:list[str]=Field(min_length=1,max_length=8)


class BindingPreview(Strict):
    declaration:Declaration
    agent_id:str|None=Field(default=None,pattern=r'^agent-[a-zA-Z0-9_-]{1,71}$')
    template_id:str=Field(pattern=r'^template-[a-zA-Z0-9_-]{1,71}$')
    managed_templates:dict[str,str]=Field(default_factory=dict)
    browser_policy:BrowserPolicy|None=None
    skill_version_ids:list[str]=Field(default_factory=list,max_length=3)
    knowledge_version_ids:list[str]=Field(default_factory=list,max_length=4)
    memory_namespace_id:str|None=Field(default=None,min_length=1,max_length=80)


def make_router(store, authenticate):
    router = APIRouter(prefix='/agentone/v3/harness', tags=['Harness declarations'])

    @router.get('/catalog')
    def listing(who=Depends(authenticate)):
        return catalog()

    @router.post('/preview')
    def preview(payload: Declaration, who=Depends(authenticate)):
        try:
            with store.tx() as con:
                require(con, who['id'], 'register')
                result = compile_manifest(payload.model_dump())
                for permission in result['required_permissions']:
                    if permission != 'invoke':
                        require(con, who['id'], permission)
                return result
        except Denied:
            raise HTTPException(403, 'Harness authoring or model permission not granted')
        except CatalogChanged as error:
            raise HTTPException(409, str(error))
        except ValueError as error:
            raise HTTPException(422, str(error))

    @router.get('/templates')
    def templates(who=Depends(authenticate)):
        from .harness_bindings import eligible_templates
        try:
            with store.tx() as con:
                require(con,who['id'],'register')
                return eligible_templates(con)
        except Denied:
            raise HTTPException(403,'Harness authoring permission not granted')

    @router.get('/managed-templates')
    def managed_templates(who=Depends(authenticate)):
        from .harness_bindings import eligible_browser_templates,eligible_code_templates
        try:
            with store.tx() as con:
                require(con,who['id'],'register')
                return {'browser':eligible_browser_templates(con,who['id']),'code_execution':eligible_code_templates(con,who['id'])}
        except Denied:raise HTTPException(403,'Harness authoring permission not granted')

    @router.get('/remote-connections')
    def remote_connections(who=Depends(authenticate)):
        from .harness_bindings import eligible_remote_connections
        try:
            with store.tx() as con:
                require(con,who['id'],'register')
                return eligible_remote_connections(con,who['id'])
        except Denied:raise HTTPException(403,'Harness authoring permission not granted')

    @router.post('/preview-binding')
    def preview_binding(payload:BindingPreview,who=Depends(authenticate)):
        from .harness_bindings import enabled_main
        from .managed_contract import freeze
        try:
            with store.tx() as con:
                require(con,who['id'],'register')
                compiled=compile_manifest(payload.declaration.model_dump())
                for permission in compiled['required_permissions']:
                    if permission!='invoke':require(con,who['id'],permission)
                main=enabled_main(con,payload.template_id)
                managed=freeze(con,who['id'],compiled,main,payload.managed_templates,payload.browser_policy.model_dump() if payload.browser_policy else None)
                from .mcp_remote_bindings import freeze as freeze_remote
                remote=freeze_remote(con,who['id'],compiled)
                from .long_memory_bindings import freeze as freeze_memory
                long_memory=freeze_memory(con,who['id'],compiled,payload.agent_id)
                if payload.memory_namespace_id is not None and (not long_memory or payload.memory_namespace_id!=long_memory['namespace_id']):raise Conflict('Selected Memory resource is not the current owner and Agent namespace')
                from .skill_bindings import freeze as freeze_skills,describe
                skills=freeze_skills(con,who['id'],payload.skill_version_ids,'standard' if compiled['loop_owner']=='platform' else 'byo')
                from .knowledge_bindings import freeze as freeze_knowledge
                knowledge=freeze_knowledge(con,who['id'],compiled,payload.knowledge_version_ids)
                from .business_bindings import freeze as freeze_business
                business=freeze_business(con,who['id'],compiled)
                return compiled|({'business_mcp':business} if business else {})|({'knowledge':knowledge} if knowledge else {})|({'skills':describe(skills)} if skills else {})|({'memory_longterm':long_memory} if long_memory else {})|({'remote_mcp':remote} if remote else {})|{'main':main}|({'managed':managed} if managed else {})
        except Denied:raise HTTPException(403,'Harness or capability permission not granted')
        except Missing:raise HTTPException(404,'Agent or Memory resource not found')
        except CatalogChanged as error:raise HTTPException(409,str(error))
        except Conflict as error:
            if str(error)=='Create the Agent long-term Memory namespace before publication':raise HTTPException(409,{'code':'MEMORY_NAMESPACE_REQUIRED'})
            raise HTTPException(409,str(error))
        except ValueError as error:
            if str(error)=='Managed publication exceeds the platform resource budget':raise HTTPException(422,{'code':'RESOURCE_BUDGET_EXCEEDED'})
            raise HTTPException(422,str(error))

    return router
