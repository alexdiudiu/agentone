"""V2 owner-scoped BYO conversation resources; no implicit admin content access."""
import base64
import functools
import hashlib
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from pydantic import Field
from .agent_api import Strict, Version
from .product_api import Publish as Policy
from .agent_domain import AgentDomain, Missing, Quota, filename
from .conversation_protocol import PROTOCOL
from .conversations import Conversations
from .db import Conflict
from .products import Denied
from .harness_api import Declaration,BrowserPolicy


class HarnessSelection(Strict):
    declaration: Declaration
    template_id: str = Field(pattern=r'^template-[a-f0-9]{32}$')
    managed_templates: dict[str, str] | None = Field(default=None, max_length=2)
    browser_policy: BrowserPolicy | None = None
    skill_version_ids: list[str] | None = Field(default=None,max_length=3)
    knowledge_version_ids: list[str] | None = Field(default=None,max_length=4)
    memory_namespace_id: str | None = Field(default=None,min_length=1,max_length=80)


class Register(Version):
    protocol: Literal['agentone-conversation-v2'] = PROTOCOL
    name: str = Field(min_length=1, max_length=80, pattern=r'.*\S.*')
    input_mode: Literal['text', 'json'] = 'text'
    prompt_mode: Literal['code', 'external'] = 'code'


class Publish(Policy):
    system: str = Field(default='', max_length=4096)
    harness: HarnessSelection | None = None


class Turn(Strict):
    expected_version: int = Field(ge=0, strict=True)
    expected_workspace_revision: int = Field(ge=0, strict=True)
    input: dict = Field(max_length=1)


class CSV(Strict):
    expected_version: int = Field(ge=0, strict=True)
    expected_workspace_revision: int = Field(ge=0, strict=True)
    csv_text: str = Field(min_length=1, max_length=12000)


class Status(Strict):
    expected_revision: int = Field(ge=0, strict=True)
    online: bool = Field(strict=True)


class Empty(Strict):
    pass

class DraftInput(Strict):
    name:str=Field(min_length=1,max_length=80)
    mode:Literal['configured','byo']
    source_b64:str=Field(default='',max_length=40000)
    dependency_profile:Literal['stdlib-v1','langgraph-v1']='stdlib-v1'
    input_mode:Literal['text','json']='text'
    prompt_mode:Literal['code','external']='external'
    system:str=Field(default='',max_length=4096)
    policy:Policy
    harness:HarnessSelection | None = None

class DraftUpdate(Strict):
    expected_revision:int=Field(ge=0,strict=True)
    body:DraftInput

class DraftRelease(Strict):
    expected_revision:int=Field(ge=0,strict=True)
    purpose:Literal['debug','publish']

class RevisionInput(Strict):
    expected_revision:int=Field(ge=0,strict=True)

class Availability(RevisionInput):
    online:bool=Field(strict=True)

class DefaultRelease(RevisionInput):
    publication_id:str=Field(min_length=1,max_length=80)

class LifecycleAction(Strict):
    action:Literal['archive','delete','stop','close','cleanup']
    expected_revision:int=Field(default=0,ge=0,strict=True)

class MemoryKey(Strict):
    key:str=Field(min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_.-]+$')

class Revoke(Strict):
    kind:Literal['model','mcp','memory','mcp_remote','memory_longterm','mcp_business']

class DeleteFile(Strict):
    name:str=Field(min_length=1,max_length=64)
    expected_revision:int=Field(ge=0,strict=True)


def make_router(store, authenticate):
    router = APIRouter(prefix='/agentone/v2', tags=['Private conversations v2'])
    domain = Conversations(store)
    def guarded(fn):
        @functools.wraps(fn)
        def call(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except Denied:
                raise HTTPException(403, 'Permission not granted')
            except Missing:
                raise HTTPException(404, 'Resource not found')
            except Conflict as error:
                raise HTTPException(409, str(error))
            except (ValueError, Quota, UnicodeError) as error:
                raise HTTPException(422, str(error))
        return call

    def checked(owner, ref, tid):
        with store.tx() as con:
            conversation = AgentDomain.owned(con, 'conversations', ref, owner)
            domain._reconcile(con, conversation)
            turn = domain.turn(con, owner, tid)
            if turn['conversation_id'] != ref:
                raise Missing('Turn not found')
            return turn

    from .drafts import Drafts
    drafts=Drafts(store)
    from .lifecycle import Lifecycle
    lifecycle=Lifecycle(store)

    @router.post('/products/{ref}/availability')
    @guarded
    def availability(ref:str,payload:Availability,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return lifecycle.availability(who['id'],ref,payload.online,payload.expected_revision,key)

    @router.post('/publications/{ref}/lifecycle')
    @guarded
    def publication_lifecycle(ref:str,payload:LifecycleAction,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return lifecycle.publication(who['id'],ref,payload.action,payload.expected_revision,key)

    @router.post('/drafts/{ref}/lifecycle')
    @guarded
    def draft_lifecycle(ref:str,payload:LifecycleAction,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return lifecycle.draft(who['id'],ref,payload.action,payload.expected_revision,key)

    @router.post('/products/{ref}/lifecycle')
    @guarded
    def product_lifecycle(ref:str,payload:LifecycleAction,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return lifecycle.product(who['id'],ref,payload.action,key)

    @router.post('/conversations/{ref}/lifecycle')
    @guarded
    def conversation_lifecycle(ref:str,payload:LifecycleAction,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        if payload.action=='close':return lifecycle.close(who['id'],ref,payload.expected_revision,key)
        if payload.action=='cleanup':return lifecycle.cleanup(who['id'],ref,key)
        raise ValueError('Invalid conversation action')

    @router.get('/conversations/{ref}/data')
    @guarded
    def data(ref:str,who=Depends(authenticate)):
        with store.tx() as con:
            c=AgentDomain.owned(con,'conversations',ref,who['id'])
            documents=[{'key':r['key'],'value':json.loads(r['value_json'])} for r in con.execute('SELECT key,value_json FROM memory_documents WHERE namespace_id=? ORDER BY key',(c['memory_id'],))] if c['memory_id'] else []
            bindings=[dict(r) for r in con.execute('SELECT kind,state FROM external_bindings WHERE revision_id=?',(c['revision_id'],))]
            memory=con.execute('SELECT state FROM memory_bindings WHERE revision_id=?',(c['revision_id'],)).fetchone()
            if memory:bindings.append({'kind':'memory','state':memory[0]})
            calls=con.execute("SELECT x.status,x.response_json FROM external_calls x JOIN conversation_turns t ON t.execution_id=x.execution_id WHERE t.conversation_id=? AND x.kind='model'",(ref,)).fetchall()
            usage={};unknown=0;confirmed=0
            for r in calls:
                if r['status'] in ('PENDING','DOWNSTREAM_TIMEOUT','DOWNSTREAM_FAILED','INTERRUPTED'):unknown+=1
                try:
                    response=json.loads(r['response_json'] or '{}')
                    if response.get('real_model_call') is True:confirmed+=1
                    for k,v in response.get('usage',{}).items():
                        if type(v) is int:usage[k]=usage.get(k,0)+v
                except (ValueError,TypeError):pass
            cleanup=con.execute('SELECT id,state,error FROM conversation_cleanup WHERE conversation_id=?',(ref,)).fetchone()
            audit=[dict(r) for r in con.execute('SELECT action,created_at FROM lifecycle_audit WHERE owner=? AND resource_id=? ORDER BY seq DESC LIMIT 20',(who['id'],ref))]
            return {'memory_id':c['memory_id'],'documents':documents,'bindings':bindings,'model_requests':len(calls),'model_calls':confirmed,'unknown_model_results':unknown,'usage':usage,'cleanup':dict(cleanup) if cleanup else None,'audit':audit}

    @router.post('/conversations/{ref}/memory-delete')
    @guarded
    def delete_memory(ref:str,payload:MemoryKey,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        from .products import Products,require
        def action(con):
            c=AgentDomain.owned(con,'conversations',ref,who['id']);lifecycle.idle(con,c)
            if c['state'] not in ('ACTIVE','CLOSED') or not c['memory_id']:raise Conflict('Memory unavailable')
            con.execute('DELETE FROM memory_documents WHERE namespace_id=? AND key=?',(c['memory_id'],payload.key));lifecycle.audit(con,who['id'],ref,'MEMORY_KEY_DELETED')
            return {'deleted':True}
        return Products(store).mutation(who['id'],'memory-delete:'+ref,key,payload.model_dump(),'workspace_write',action)

    @router.post('/conversations/{ref}/revoke')
    @guarded
    def revoke(ref:str,payload:Revoke,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        from .products import Products
        def action(con):
            c=AgentDomain.owned(con,'conversations',ref,who['id'])
            if payload.kind=='memory':changed=con.execute("UPDATE memory_bindings SET state='REVOKED' WHERE revision_id=?",(c['revision_id'],)).rowcount
            else:changed=con.execute("UPDATE external_bindings SET state='REVOKED' WHERE revision_id=? AND kind=?",(c['revision_id'],payload.kind)).rowcount
            if not changed:raise Missing('Binding not found')
            lifecycle.audit(con,who['id'],ref,'REVOKE_'+payload.kind.upper());return {'revoked':True}
        return Products(store).mutation(who['id'],'binding-revoke:'+ref,key,payload.model_dump(),'invoke',action)

    @router.post('/conversations/{ref}/file-delete')
    @guarded
    def delete_file(ref:str,payload:DeleteFile,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        from .products import Products,TransactionStore
        filename(payload.name)
        def action(con):
            c=AgentDomain.owned(con,'conversations',ref,who['id'],live=True);lifecycle.idle(con,c)
            workspace=AgentDomain.owned(con,'agent_workspaces',c['workspace_id'],who['id'],live=True)
            row=con.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?',(workspace['id'],workspace['revision'])).fetchone()
            files=json.loads(row[0])
            if payload.name not in files:raise Missing('File not found')
            del files[payload.name];revision=AgentDomain(TransactionStore(con)).snapshot(con,workspace,files,payload.expected_revision)
            lifecycle.audit(con,who['id'],ref,'FILE_REMOVED');return {'revision':revision}
        return Products(store).mutation(who['id'],'file-delete:'+ref,key,payload.model_dump(),'workspace_write',action)

    @router.get('/drafts')
    def draft_list(who=Depends(authenticate)):return drafts.listing(who['id'])

    @router.get('/drafts/{ref}')
    @guarded
    def draft_get(ref:str,who=Depends(authenticate)):return drafts.get(who['id'],ref)

    @router.post('/drafts',status_code=201)
    @guarded
    def draft_create(payload:DraftInput,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return drafts.create(who['id'],payload.model_dump(exclude_none=True),key)

    @router.post('/drafts/{ref}')
    @guarded
    def draft_update(ref:str,payload:DraftUpdate,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return drafts.update(who['id'],ref,payload.expected_revision,payload.body.model_dump(exclude_none=True),key)

    @router.post('/drafts/{ref}/releases',status_code=201)
    @guarded
    def draft_release(ref:str,payload:DraftRelease,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return drafts.release(who['id'],ref,payload.expected_revision,payload.purpose,key)

    @router.post('/drafts/{ref}/versions')
    @guarded
    def draft_prepare(ref:str,payload:RevisionInput,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return drafts.prepare(who['id'],ref,payload.expected_revision,key)

    @router.post('/drafts/{ref}/default')
    @guarded
    def draft_default(ref:str,payload:DefaultRelease,who=Depends(authenticate),key:str=Header(alias='Idempotency-Key')):
        return drafts.default(who['id'],ref,payload.expected_revision,payload.publication_id,key)

    def turn_detail(owner, ref, tid):
        turn = checked(owner, ref, tid)
        eid = turn['execution_id']
        execution = store.query('SELECT state,cancel_requested FROM infra_executions WHERE id=? AND user_id=?', (eid, owner))[0]
        events = []
        for item in store.query('SELECT seq,kind,created_at,detail FROM events WHERE execution_id=? ORDER BY seq', (eid,)):
            entry = {k: item[k] for k in ('seq', 'kind', 'created_at')}
            if item['kind'] == 'CAPABILITY_CALL':
                try:
                    data = json.loads(item['detail'])
                    entry['call'] = {k: str(data[k])[:80] for k in ('op', 'status', 'tool') if k in data}
                except (TypeError, ValueError):
                    pass
            events.append(entry)
        return turn | {'execution': execution, 'leases': store.query('SELECT state FROM runtime_leases WHERE execution_id=?', (eid,)),
                       'events': events, 'artifacts': store.query('SELECT id,name,size,sha256 FROM artifacts WHERE execution_id=?', (eid,))}

    @router.get('/conversations/{ref}/turns/{tid}/runtime')
    @guarded
    def runtime(ref:str,tid:str,who=Depends(authenticate)):
        from .runtime_relations import RuntimeRelations
        return RuntimeRelations(store).turn(who['id'],ref,tid)

    @router.get('/capabilities')
    def capabilities(who=Depends(authenticate)):
        return {'protocol': PROTOCOL, 'conversation_supported': True, 'loop': 'byo',
                'guest_context_bytes': 131072, 'guest_output_bytes': 32768,
                'model_transport': 'conversation-v2', 'capability_request_bytes': 65536,
                'capability_response_bytes': 16384, 'capability_calls': 24, 'model_calls': 6,
                'successful_turns': 12, 'turn_attempts': 64}

    @router.post('/products', status_code=201)
    @guarded
    def register(payload: Register, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return domain.register(who['id'], payload.model_dump(exclude={'protocol'}), key)

    @router.get('/products')
    def products(who=Depends(authenticate)):
        return domain.products(who['id'])

    @router.post('/products/{ref}/publications', status_code=201)
    @guarded
    def publish(ref: str, payload: Publish, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        policy = payload.model_dump(exclude_none=True); system = policy.pop('system');harness=policy.pop('harness',None)
        return domain.publish(who['id'], ref, policy, system, key,harness=harness)

    @router.get('/publications')
    def publications(who=Depends(authenticate)):
        return domain.publications(who['id'])

    @router.get('/publications/{ref}')
    @guarded
    def publication(ref: str, who=Depends(authenticate)):
        with store.tx() as con:
            return domain.publication(con, who['id'], ref)

    @router.post('/publications/{ref}/status')
    @guarded
    def status(ref: str, payload: Status, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return domain.status(who['id'], ref, payload.model_dump(), key)

    @router.post('/publications/{ref}/conversations', status_code=201)
    @guarded
    def create(ref: str, payload: Empty, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return domain.create(who['id'], ref, key)

    @router.get('/conversations')
    def conversations(who=Depends(authenticate)):
        return domain.listing(who['id'])

    @router.get('/conversations/{ref}')
    @guarded
    def conversation(ref: str, after_seq: int = Query(default=0, ge=0), who=Depends(authenticate)):
        return domain.get(who['id'], ref, after_seq=after_seq)

    @router.post('/conversations/{ref}/turns', status_code=202)
    @guarded
    def submit(ref: str, payload: Turn, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return domain.submit(who['id'], ref, payload.model_dump(), key)

    @router.get('/conversations/{ref}/turns/{tid}')
    @guarded
    def turn(ref: str, tid: str, who=Depends(authenticate)):
        return turn_detail(who['id'], ref, tid)

    @router.post('/conversations/{ref}/turns/{tid}/cancel')
    @guarded
    def cancel(ref: str, tid: str, payload: Empty, who=Depends(authenticate)):
        domain.cancel(who['id'], ref, tid)
        return turn_detail(who['id'], ref, tid)

    @router.post('/conversations/{ref}/csv')
    @guarded
    def csv(ref: str, payload: CSV, who=Depends(authenticate), key: str = Header(alias='Idempotency-Key', min_length=1, max_length=128)):
        return domain.upload_csv(who['id'], ref, payload.model_dump(), key)

    @router.get('/conversations/{ref}/workspace')
    @guarded
    def workspace(ref: str, who=Depends(authenticate)):
        with store.tx() as con:
            conversation = AgentDomain.owned(con, 'conversations', ref, who['id'])
        value = AgentDomain(store).get_workspace(who['id'], conversation['workspace_id'])
        return {k: value[k] for k in ('id', 'revision', 'size', 'busy')} | {'files': [{'name': name, 'bytes': len(base64.b64decode(raw, validate=True))} for name, raw in value['files'].items()]}

    @router.get('/conversations/{ref}/files/{name}')
    @guarded
    def file(ref: str, name: str, who=Depends(authenticate)):
        filename(name)
        with store.tx() as con:
            conversation = AgentDomain.owned(con, 'conversations', ref, who['id'])
        workspace = AgentDomain(store).get_workspace(who['id'], conversation['workspace_id'])
        if name not in workspace['files']:
            raise Missing('File not found')
        return Response(base64.b64decode(workspace['files'][name], validate=True), media_type='text/plain', headers={'Content-Disposition': 'attachment; filename="' + name + '"'})

    @router.get('/conversations/{ref}/turns/{tid}/artifacts/{aid}')
    @guarded
    def artifact(ref: str, tid: str, aid: str, who=Depends(authenticate)):
        turn = checked(who['id'], ref, tid)
        rows = store.query('SELECT * FROM artifacts WHERE id=? AND execution_id=?', (aid, turn['execution_id']))
        if not rows:
            raise Missing('Artifact not found')
        record = rows[0]
        path = store.root / record['path']; root = (store.root / 'artifacts').resolve()
        if path.is_symlink() or not path.resolve().is_relative_to(root) or not path.is_file() or path.stat().st_size > 131072:
            raise Missing('Artifact unavailable')
        raw = path.read_bytes()
        if len(raw) != record['size'] or hashlib.sha256(raw).hexdigest() != record['sha256']:
            raise Conflict('Artifact integrity mismatch')
        return Response(raw, media_type='text/plain', headers={'Content-Disposition': 'attachment; filename="' + filename(record['name']) + '"'})

    return router
