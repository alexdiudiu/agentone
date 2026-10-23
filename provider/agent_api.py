"""Agent One prototype resource API, kept separate from Provider execution routes."""
import functools
import re
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .agent_domain import AgentDomain, Missing, Quota, PROTOCOL
from .db import Conflict
from .planner import PlanningError


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Named(Strict):
    name: str = Field(min_length=1, max_length=128)


class Version(Strict):
    source_b64: str = Field(min_length=1, max_length=40000)
    sha256: str = Field(pattern=r'^[a-f0-9]{64}$')
    protocol: Literal['agentone-python-v1'] = PROTOCOL
    dependency_profile: Literal['stdlib-v1','langgraph-v1'] = 'stdlib-v1'


class Files(Strict):
    expected_revision: int = Field(ge=0, strict=True)
    files: dict[str, str] = Field(max_length=8)


class MemoryBinding(Strict):
    namespace_id: str = Field(max_length=80)
    operations: list[Literal['get', 'put', 'delete']] = Field(min_length=1, max_length=3)


class MCPBinding(Strict):
    server_id: Literal['runtime-docs-v1']
    tools: list[Literal['runtime_info','workspace_rules']] = Field(min_length=1,max_length=2)


class ModelBinding(Strict):
    connection_id: Literal['deepseek-anthropic-v1']


class Session(Strict):
    name: str = Field(min_length=1,max_length=128)
    workspace_id: str = Field(max_length=80)


class Revision(Strict):
    mcp_binding: MCPBinding | None = None
    model_binding: ModelBinding | None = None
    memory_binding: MemoryBinding | None = None
    version_id: str = Field(max_length=80)
    workspace_id: str = Field(max_length=80)
    runtime_kind: Literal['auto', 'container', 'microvm', 'vm'] = 'auto'
    required_isolation: Literal['any', 'dedicated_kernel', 'full_system'] = 'dedicated_kernel'
    timeout_seconds: int = Field(default=60, ge=1, le=300, strict=True)


class Invoke(Strict):
    session_id: str | None = Field(default=None,max_length=80)
    expected_workspace_revision: int = Field(ge=0, strict=True)
    input: dict = Field(default_factory=dict, max_length=64)


def make_router(store, authenticate, execution_detail):
    router = APIRouter(prefix='/agentone/v1', tags=['Agent One prototype'])
    domain = AgentDomain(store)

    def guarded(fn):
        @functools.wraps(fn)
        def call(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Missing as error:
                raise HTTPException(404, str(error))
            except Conflict as error:
                raise HTTPException(409, str(error))
            except Quota as error:
                raise HTTPException(422, str(error))
            except (ValueError, UnicodeError) as error:
                raise HTTPException(422, str(error))
        return call

    @router.post('/assets', status_code=201)
    @guarded
    def asset(payload: Named, who=Depends(authenticate)):
        return domain.asset(who['id'], payload.name)

    @router.get('/assets')
    def assets(who=Depends(authenticate)):
        return store.query('SELECT * FROM agent_assets WHERE owner=? ORDER BY created_at DESC LIMIT 100', (who['id'],))

    @router.post('/assets/{ref}/versions', status_code=201)
    @guarded
    def version(ref: str, payload: Version, who=Depends(authenticate)):
        return domain.version(who['id'], ref, payload.source_b64, payload.sha256, payload.protocol, payload.dependency_profile)

    @router.get('/versions/{ref}')
    @guarded
    def version_detail(ref: str, who=Depends(authenticate)):
        with store.tx() as con:
            value = domain.owned(con, 'agent_versions', ref, who['id'])
            value.pop('source_b64')
            value.update(domain.version_dependency(con,ref))
            return value

    @router.post('/workspaces', status_code=201)
    @guarded
    def workspace(payload: Named, who=Depends(authenticate)):
        return domain.workspace(who['id'], payload.name)

    @router.get('/workspaces/{ref}')
    @guarded
    def workspace_detail(ref: str, who=Depends(authenticate)):
        return domain.get_workspace(who['id'], ref)

    @router.put('/workspaces/{ref}/files')
    @guarded
    def workspace_files(ref: str, payload: Files, who=Depends(authenticate)):
        return domain.update_workspace(who['id'], ref, payload.expected_revision, payload.files)

    @router.delete('/workspaces/{ref}')
    @guarded
    def delete_workspace(ref: str, who=Depends(authenticate)):
        return domain.delete_workspace(who['id'], ref)

    @router.get('/workspaces/{ref}/events')
    @guarded
    def workspace_events(ref: str, who=Depends(authenticate)):
        with store.tx() as con:
            domain.owned(con, 'agent_workspaces', ref, who['id'])
            return [dict(x) for x in con.execute('SELECT seq,kind,detail,created_at FROM workspace_events WHERE workspace_id=? ORDER BY seq', (ref,)).fetchall()]

    @router.post('/service-revisions', status_code=201)
    @guarded
    def revision(payload: Revision, who=Depends(authenticate)):
        data = payload.model_dump()
        version, workspace = data.pop('version_id'), data.pop('workspace_id')
        binding = data.pop('memory_binding')
        mcp, model = data.pop('mcp_binding'),data.pop('model_binding')
        return domain.revision(who['id'], version, workspace, data, binding,mcp,model)

    @router.get('/service-revisions/{ref}')
    @guarded
    def revision_detail(ref: str, who=Depends(authenticate)):
        with store.tx() as con:
            return domain.owned(con, 'agent_service_revisions', ref, who['id'])

    @router.post('/service-revisions/{ref}/executions', status_code=202)
    @guarded
    def invoke(ref: str, payload: Invoke, who=Depends(authenticate),
               key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        if not re.fullmatch(r'[A-Za-z0-9_.:-]+', key):
            raise HTTPException(400, 'Invalid idempotency key')
        eid = domain.submit(who['id'], ref, payload.expected_workspace_revision, payload.input, key,payload.session_id)
        return execution_detail(eid, who)

    from .capabilities import Capabilities
    capabilities = Capabilities(store)

    @router.post('/memory-namespaces', status_code=201)
    @guarded
    def memory_create(payload: Named, who=Depends(authenticate)):
        return capabilities.create(who['id'], payload.name)

    @router.get('/memory-namespaces/{ref}')
    @guarded
    def memory_detail(ref: str, who=Depends(authenticate)):
        return capabilities.get(who['id'], ref)

    @router.delete('/memory-namespaces/{ref}')
    @guarded
    def memory_delete(ref: str, who=Depends(authenticate)):
        return capabilities.delete(who['id'], ref)

    @router.get('/memory-namespaces/{ref}/events')
    @guarded
    def memory_events(ref: str, after: int = 0, who=Depends(authenticate)):
        if after < 0:
            raise ValueError('Invalid cursor')
        return capabilities.events(who['id'], ref, after)

    @router.delete('/service-revisions/{ref}/memory-binding')
    @guarded
    def memory_revoke(ref: str, who=Depends(authenticate)):
        return capabilities.revoke(who['id'], ref)

    from .external_capabilities import ExternalCapabilities
    external = ExternalCapabilities(store)
    from .sessions import Sessions
    sessions = Sessions(store)

    @router.get('/mcp-catalog')
    def mcp_catalog(who=Depends(authenticate)):
        from .mcp_catalog import SERVER_ID, TOOLS, CATALOG_SHA256
        return {'server_id':SERVER_ID,'tools':TOOLS,'catalog_sha256':CATALOG_SHA256}

    @router.delete('/service-revisions/{ref}/mcp-binding')
    @guarded
    def mcp_revoke(ref: str,who=Depends(authenticate)):
        return external.revoke(who['id'],ref,'mcp')

    @router.delete('/service-revisions/{ref}/model-binding')
    @guarded
    def model_revoke(ref: str,who=Depends(authenticate)):
        return external.revoke(who['id'],ref,'model')

    @router.post('/sessions',status_code=201)
    @guarded
    def session_create(payload: Session,who=Depends(authenticate)):
        return sessions.create(who['id'],payload.name,payload.workspace_id)

    @router.get('/sessions/{ref}')
    @guarded
    def session_get(ref: str,who=Depends(authenticate)):
        return sessions.get(who['id'],ref)

    @router.delete('/sessions/{ref}')
    @guarded
    def session_close(ref: str,who=Depends(authenticate)):
        return sessions.close(who['id'],ref)

    return router
