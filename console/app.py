"""LAN experience BFF. Fixed preset only; no browser-facing Provider credential."""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

ROOT = Path(__file__).parent / 'static'
HOSTS = {'192.168.12.215:18180', '127.0.0.1:18180', 'localhost:18180'}
TERMINAL = {'SUCCEEDED', 'FAILED', 'CANCELED'}
app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
sessions = {}
attempts = {}
lock = threading.Lock()


def config():
    return json.loads(Path(os.environ.get('CONSOLE_CONFIG', '/run/secrets/console.json')).read_text())


def upstream(path, method='GET', payload=None, key=None, *, owner='user-a'):
    users = json.loads(Path(os.environ.get('CONSOLE_USERS', '/run/secrets/users.json')).read_text())
    headers = {'Authorization': 'Bearer ' + users[owner]['token']}
    if payload is not None:
        headers['Content-Type'] = 'application/json'
    if key:
        headers['Idempotency-Key'] = key
    req = urllib.request.Request('http://127.0.0.1:18100' + path,
        data=json.dumps(payload).encode() if payload is not None else None, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=12) as r:
            data = r.read(262145)
            if len(data) > 262144:
                raise HTTPException(502, '响应超过实验工作台上限')
            return json.loads(data)
    except urllib.error.HTTPError as e:
        # Upstream error bodies can contain internal details. Do not forward them.
        messages = {403: '当前身份未获此操作权限。', 409: '工作区正在使用、版本已变化或幂等请求冲突，请刷新后检查原运行。',
                    429: '已达到实验资源配额。', 422: '任务参数未通过校验。', 404: '资源不存在。'}
        raise HTTPException(e.code if e.code in messages else 502, messages.get(e.code, '运行服务暂不可用'))
    except (OSError, ValueError):
        raise HTTPException(503, '连接中断，提交结果可能未知；请保留原请求并重试确认。')


@app.middleware('http')
async def boundary(request: Request, call_next):
    host = request.headers.get('host', '')
    if host not in HOSTS:
        return JSONResponse({'detail': 'Host denied'}, status_code=403)
    if request.method not in {'GET', 'HEAD'}:
        if (request.headers.get('origin') != 'http://' + host
            or request.headers.get('x-console-request') != '1'
            or request.headers.get('content-type', '').split(';')[0] != 'application/json'):
            return JSONResponse({'detail': 'Origin/request denied'}, status_code=403)
        try:
            length = int(request.headers.get('content-length', '0'))
        except ValueError:
            length = 99999
        maximum = 45000 if request.url.path == '/console/api/products' and request.method == 'POST' else 4096
        if re.fullmatch(r'/console/api/publications/[A-Za-z0-9_-]{1,80}/csv', request.url.path) and request.method == 'POST':
            maximum = 20000
        if length > maximum or len(await request.body()) > maximum:
            return JSONResponse({'detail': 'Request too large'}, status_code=413)
    response = await call_next(request)
    response.headers.update({'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff',
        'Referrer-Policy': 'no-referrer', 'X-Frame-Options': 'DENY',
        'Content-Security-Policy': "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"})
    return response


def authenticated(request: Request):
    token = request.cookies.get('agentone_console', '')
    with lock:
        now = time.time()
        for key in list(sessions):
            if sessions[key] < now:
                del sessions[key]
        if token not in sessions:
            raise HTTPException(401, '请登录实验工作台')
    return True


@app.get('/console/api/auth')
def auth_status(request: Request):
    try:
        authenticated(request)
        return {'authenticated': True}
    except HTTPException:
        return {'authenticated': False}


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


class Login(Strict):
    code: str = Field(min_length=1, max_length=128)


class Run(Strict):
    runtime_kind: Literal['container', 'vm', 'microvm']
    question: str = Field(min_length=1, max_length=300)
    expected_workspace_revision: int = Field(ge=0, strict=True)


@app.post('/console/api/login')
def login(payload: Login, request: Request, response: Response):
    ip = request.client.host
    with lock:
        now = time.time()
        # Bounded per-IP tracking even if the console is reached unexpectedly.
        for address in list(attempts):
            attempts[address] = [x for x in attempts[address] if now - x < 60]
            if not attempts[address]:
                del attempts[address]
        if len(attempts) >= 256 and ip not in attempts:
            raise HTTPException(429, '请稍后重试')
        failures = attempts.setdefault(ip, [])
        if len(failures) >= 5:
            raise HTTPException(429, '访问码错误次数过多，请一分钟后重试')
        c = config()
        digest = hashlib.pbkdf2_hmac('sha256', payload.code.encode(), bytes.fromhex(c['salt']), 200000).hex()
        if not hmac.compare_digest(digest, c['code_hash']):
            failures.append(now)
            raise HTTPException(401, '访问码不正确')
        attempts.pop(ip, None)
        if len(sessions) >= 32:
            raise HTTPException(429, '登录会话已满')
        token = secrets.token_urlsafe(32)
        sessions[token] = now + 8 * 3600
    response.set_cookie('agentone_console', token, httponly=True, samesite='strict',
                        max_age=28800, path='/console')
    return {'ok': True}


@app.post('/console/api/logout')
def logout(request: Request, response: Response, auth=Depends(authenticated)):
    with lock:
        sessions.pop(request.cookies.get('agentone_console'), None)
    response.delete_cookie('agentone_console', path='/console')
    return {'ok': True}


def session(c):
    return upstream('/agentone/v1/sessions/' + c['session_id'])


def checked(eid, c):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', eid):
        raise HTTPException(404)
    if eid not in {x['id'] for x in session(c)['executions']}:
        raise HTTPException(404, '运行不属于此体验 Session')


def summary(d):
    plan = d.get('plan') or {}
    leases = d.get('leases', [])
    return {k: d.get(k) for k in ('id', 'state', 'created_at', 'updated_at')} | {
        'runtime_kind': plan.get('runtime_kind'),
        'error': '运行失败，请查看阶段记录或联系维护者。' if d.get('state') == 'FAILED' else None,
        'cancel_requested': bool(d.get('cancel_requested')),
        'resources_released': all(x.get('state') == 'RELEASED' for x in leases)}


@app.get('/console/api/state')
def state(auth=Depends(authenticated)):
    c = config()
    w = upstream('/agentone/v1/workspaces/' + c['workspace_id'])
    m = upstream('/agentone/v1/memory-namespaces/' + c['memory_id'])
    s = session(c)
    health = upstream('/health')
    value = None
    try:
        value = json.loads(base64.b64decode(w['files'].get('combined.json', '') or 'e30='))
    except (ValueError, TypeError):
        pass
    return {'agent': {'name': 'LangGraph · Runtime Guide', 'version': c['source_sha'][:12],
                     'framework': 'LangGraph 1.2.16', 'preset': True},
            'healthy': health['status'] == 'ok' and isinstance(health.get('worker_heartbeat_age'), (int, float)) and health['worker_heartbeat_age'] < 10,
            'workspace': {k: w.get(k) for k in ('id', 'revision', 'busy', 'size')} | {'value': value},
            'memory': {k: m.get(k) for k in ('id', 'document_count', 'bytes')},
            'session_id': c['session_id'], 'executions': s['executions'][-20:][::-1],
            'history_limit_reached': len(s['executions']) >= 100}


@app.post('/console/api/run')
def run(payload: Run, request: Request, auth=Depends(authenticated)):
    key = request.headers.get('idempotency-key', '')
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', key):
        raise HTTPException(422, '缺少有效幂等键')
    c = config()
    if payload.runtime_kind not in c['revisions']:
        raise HTTPException(422, '此运行环境尚未配置')
    # Preserve original key+body retries; Provider checks idempotency before busy/revision.
    d = upstream('/agentone/v1/service-revisions/' + c['revisions'][payload.runtime_kind] + '/executions',
        'POST', {'session_id': c['session_id'], 'expected_workspace_revision': payload.expected_workspace_revision,
                 'input': {'kind': payload.runtime_kind, 'question': payload.question}}, key)
    return summary(d)


@app.get('/console/api/executions/{eid}')
def execution(eid: str, auth=Depends(authenticated)):
    c = config()
    checked(eid, c)
    d = upstream('/api/v1/executions/' + eid)
    # Event detail and guest logs can contain paths and request data. Return event names only.
    events = upstream('/api/v1/executions/' + eid + '/events')
    result = None
    if d['state'] == 'SUCCEEDED':
        artifacts = upstream('/api/v1/executions/' + eid + '/artifacts')
        for a in artifacts:
            if a['name'] == 'result.json' and a['size'] <= 131072:
                raw = upstream('/api/v1/artifacts/' + a['id'] + '/download').get('result', {})
                # Bounded, typed public evidence only; all rendered with textContent.
                result = {k: raw.get(k) for k in ('framework', 'framework_version', 'model_mode',
                    'real_model_call', 'previous_workspace_runs', 'previous_memory', 'runs', 'trace', 'final_content')}
    public_events = []
    for e in events:
        item = {k: e.get(k) for k in ('seq', 'kind', 'created_at')}
        if e['kind'] == 'CAPABILITY_CALL':
            try:
                detail = json.loads(e['detail'])
                item['call'] = {k: detail[k] for k in ('op', 'status', 'duration_ms') if k in detail}
            except (ValueError, TypeError):
                pass
        public_events.append(item)
    return summary(d) | {'events': public_events, 'result': result}


@app.post('/console/api/executions/{eid}/cancel')
def cancel(eid: str, auth=Depends(authenticated)):
    checked(eid, config())
    return summary(upstream('/api/v1/executions/' + eid + '/cancel', 'POST', {}))


@app.get('/console')
@app.get('/console/')
def index():
    return FileResponse(ROOT / 'index.html')


@app.get('/console/static/{name}')
def static(name: Literal['app.js', 'style.css', 'author.js']):
    return FileResponse(ROOT / name)

# Private authoring uses an operator-granted owner, never a browser-supplied identity.
def author_upstream(path, method='GET', payload=None, key=None):
    owner = config().get('authoring_owner')
    if not owner or owner in {'user-a', 'user-b', 'admin'}:
        raise HTTPException(403, '自助接入尚未授权')
    return upstream(path, method, payload, key, owner=owner)


def valid_ref(ref):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', ref):
        raise HTTPException(404)
    return ref


def idem(request):
    key = request.headers.get('idempotency-key', '')
    if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', key):
        raise HTTPException(422, '缺少有效幂等键')
    return key


class RegisterAgent(Strict):
    name: str = Field(min_length=1, max_length=80, pattern=r'.*\S.*')
    source_b64: str = Field(min_length=1, max_length=40000)
    dependency_profile: Literal['stdlib-v1', 'langgraph-v1', 'csv-report'] = 'stdlib-v1'


class PublishAgent(Strict):
    runtime_kind: Literal['vm', 'microvm', 'auto', 'container'] = 'vm'
    timeout_seconds: int = Field(default=180, ge=1, le=300, strict=True)
    memory_operations: list[Literal['get', 'put', 'delete']] = Field(default_factory=list, max_length=3)
    mcp_tools: list[Literal['runtime_info', 'workspace_rules']] = Field(default_factory=list, max_length=2)
    model: bool = Field(default=False, strict=True)


class InvokeAgent(Strict):
    expected_workspace_revision: int = Field(ge=0, strict=True)
    input: dict = Field(default_factory=dict, max_length=64)


@app.get('/console/api/products')
def products(auth=Depends(authenticated)):
    return {'products': author_upstream('/agentone/v1/products'),
            'publications': author_upstream('/agentone/v1/publications')}


@app.post('/console/api/products', status_code=201)
def register_agent(payload: RegisterAgent, request: Request, auth=Depends(authenticated)):
    data = payload.model_dump()
    try:
        source = base64.b64decode(payload.source_b64, validate=True)
        source.decode('utf-8')
    except (ValueError, UnicodeError):
        raise HTTPException(422, '源码必须为 UTF-8 Python 文件')
    if not 0 < len(source) <= 30000 or b'\x00' in source:
        raise HTTPException(422, '源码大小或内容无效')
    data['sha256'] = hashlib.sha256(source).hexdigest()
    return author_upstream('/agentone/v1/products', 'POST', data, idem(request))


@app.post('/console/api/products/{ref}/publications', status_code=201)
def publish_agent(ref: str, payload: PublishAgent, request: Request, auth=Depends(authenticated)):
    return author_upstream('/agentone/v1/products/' + valid_ref(ref) + '/publications', 'POST', payload.model_dump(), idem(request))


@app.get('/console/api/publications/{ref}')
def publication(ref: str, auth=Depends(authenticated)):
    d = author_upstream('/agentone/v1/publications/' + valid_ref(ref))
    # Whitelist workspace content and metadata; no owner/config internals.
    w = d['workspace']
    d['workspace'] = {k: w[k] for k in ('id', 'revision', 'busy', 'size', 'files')}
    if d['memory']:
        d['memory'] = {k: d['memory'][k] for k in ('id', 'document_count', 'bytes')}
    return d


@app.post('/console/api/publications/{ref}/executions', status_code=202)
def invoke_agent(ref: str, payload: InvokeAgent, request: Request, auth=Depends(authenticated)):
    return summary(author_upstream('/agentone/v1/publications/' + valid_ref(ref) + '/executions', 'POST', payload.model_dump(), idem(request)))


@app.get('/console/api/publications/{ref}/executions/{eid}')
def author_execution(ref: str, eid: str, auth=Depends(authenticated)):
    d = author_upstream('/agentone/v1/publications/' + valid_ref(ref) + '/executions/' + valid_ref(eid))
    events = author_upstream('/api/v1/executions/' + eid + '/events')
    result = None
    artifacts = author_upstream('/api/v1/executions/' + eid + '/artifacts')
    for a in artifacts:
        if a['name'] == 'result.json' and a['size'] <= 131072 and d['state'] == 'SUCCEEDED':
            result = author_upstream('/api/v1/artifacts/' + valid_ref(a['id']) + '/download').get('result')
    public = []
    for e in events:
        item = {k: e.get(k) for k in ('seq', 'kind', 'created_at')}
        if e['kind'] == 'CAPABILITY_CALL':
            try:
                detail = json.loads(e['detail'])
                item['call'] = {k: detail[k] for k in ('op', 'status', 'duration_ms') if k in detail}
            except (ValueError, TypeError):pass
        public.append(item)
    return summary(d) | {'events': public, 'result': result,
        'artifacts': [{k: a[k] for k in ('name', 'size', 'sha256')} for a in artifacts]}


@app.post('/console/api/publications/{ref}/executions/{eid}/cancel')
def author_cancel(ref: str, eid: str, auth=Depends(authenticated)):
    return summary(author_upstream('/agentone/v1/publications/' + valid_ref(ref) + '/executions/' + valid_ref(eid) + '/cancel', 'POST', {}))


@app.get('/console/api/agent-template/{profile}')
def agent_template(profile: Literal['stdlib-v1', 'langgraph-v1', 'csv-report'], auth=Depends(authenticated)):
    return FileResponse(Path(__file__).parent / 'templates' / (profile + '.py'), filename='agent.py', media_type='text/plain')


class UploadCSV(Strict):
    expected_workspace_revision: int = Field(ge=0, strict=True)
    csv_text: str = Field(min_length=1, max_length=12000)


@app.post('/console/api/publications/{ref}/csv')
def upload_csv(ref: str, payload: UploadCSV, request: Request, auth=Depends(authenticated)):
    if not 0 < len(payload.csv_text.encode('utf-8')) <= 12000 or '\x00' in payload.csv_text:
        raise HTTPException(422, 'CSV必须为1–12000字节UTF-8文本，不能包含NUL')
    return author_upstream('/agentone/v1/publications/' + valid_ref(ref) + '/csv', 'POST', payload.model_dump(), idem(request))


@app.get('/console/api/publications/{ref}/files/{name}')
def workspace_download(ref: str, name: Literal['data.csv', 'report.md', 'stats.json', 'history.json'], auth=Depends(authenticated)):
    d = author_upstream('/agentone/v1/publications/' + valid_ref(ref))
    encoded = d['workspace']['files'].get(name)
    if encoded is None:
        raise HTTPException(404, '当前Workspace中没有此文件')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise HTTPException(502, 'Workspace文件不可读')
    if len(raw) > 32000:
        raise HTTPException(502, '文件超过下载上限')
    return Response(raw, media_type='text/plain; charset=utf-8', headers={
        'Content-Disposition': 'attachment; filename="' + name + '"', 'X-Content-Type-Options': 'nosniff'})


@app.get('/console/api/csv-sample/{name}')
def csv_sample(name: Literal['sample.csv', 'sample-next.csv'], auth=Depends(authenticated)):
    return FileResponse(Path(__file__).parent / 'templates' / name, filename=name, media_type='text/plain')
