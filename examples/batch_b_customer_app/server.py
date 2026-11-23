#!/usr/bin/env python3
"""Minimal Batch B customer-app reference backend.

Browser -> this backend -> AgentOne Endpoint.  The application credential and
end-user HMAC assertion stay server-side; the browser only gets a demo cookie.
This demo login is NOT a production account system.

Env:
  AGENTONE_BASE_URL       e.g. http://172.16.3.14:30088
  AGENTONE_APP_ID         customer application id
  AGENTONE_APP_TOKEN      server-side application credential (never send to browser)
  AGENTONE_DEPLOYMENT_ID  bound Endpoint deployment id
  PORT                    default 8081
"""
import base64
import hashlib
import hmac
import html
import json
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, quote, urlsplit

BASE = (os.environ.get('AGENTONE_BASE_URL') or '').rstrip('/')
APP_ID = os.environ.get('AGENTONE_APP_ID') or ''
APP_TOKEN = os.environ.get('AGENTONE_APP_TOKEN') or ''
DEPLOYMENT = os.environ.get('AGENTONE_DEPLOYMENT_ID') or ''
PORT = int(os.environ.get('PORT', '8081'))
HOST = os.environ.get('HOST', '127.0.0.1')
DEMO_USERS = ('alice', 'bob')
SESSIONS = {}   # demo user -> AgentOne session id

INDEX = r'''<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Batch B 客户示例</title>
<style>body{font:14px/1.5 -apple-system,Segoe UI,sans-serif;max-width:900px;margin:20px auto;padding:0 14px;background:#0f1117;color:#e6e8ee}
.card{border:1px solid #2a3040;border-radius:8px;padding:12px;margin:10px 0;background:#171b23}
input,button{font:inherit;padding:6px 8px;border-radius:5px;border:1px solid #333b4d;background:#0f1219;color:#e6e8ee}
button{cursor:pointer}pre{white-space:pre-wrap;background:#0b0e14;padding:8px;border-radius:6px;max-height:260px;overflow:auto}
.muted{color:#8b93a7}</style></head><body>
<h2>Batch B 客户示例应用</h2>
<p class="muted">演示登录仅用于本地示例，不是生产账户系统。应用凭据只存在于示例后端。</p>
<div class="card"><b>当前最终用户：</b><span id="user">-</span>
<button onclick="login('alice')">切换 Alice</button><button onclick="login('bob')">切换 Bob</button></div>
<div class="card"><button onclick="newSession()">新建 AgentOne 会话</button>
<span class="muted" id="sid"></span></div>
<div class="card"><input id="text" value="请分析 data.csv 的行数和 amount 合计。" style="width:70%">
<button onclick="send()">发送</button><span id="msg" class="muted"></span></div>
<div class="card"><b>工作文件</b><br>名称 <input id="fname" value="data.csv">
<input id="file" type="file"><button onclick="upload()">上传</button>
<button onclick="refresh()">刷新</button><pre id="files"></pre></div>
<div class="card"><b>会话</b><pre id="turns"></pre></div>
<script>
const $=id=>document.getElementById(id);
async function api(path,opts={}){const r=await fetch(path,{...opts,headers:{'Content-Type':'application/json',...(opts.headers||{})}});const t=await r.text();let d;try{d=JSON.parse(t)}catch(e){d={raw:t}}if(!r.ok)throw new Error(d.error||r.status);return d}
async function login(u){await fetch('/login?user='+encodeURIComponent(u),{method:'POST'});await refresh()}
async function newSession(){try{await api('/api/session',{method:'POST',body:'{}'});await refresh()}catch(e){$('msg').textContent=e.message}}
async function send(){try{const d=await api('/api/turn',{method:'POST',body:JSON.stringify({input:$('text').value})});$('msg').textContent='已提交 '+d.id.slice(0,8);for(let i=0;i<120;i++){await new Promise(r=>setTimeout(r,2000));const t=await api('/api/turn/'+d.id);if(['SUCCEEDED','FAILED','CANCELLED'].includes(t.state)){$('msg').textContent='结束：'+t.state;break}}await refresh()}catch(e){$('msg').textContent=e.message}}
async function upload(){const f=$('file').files[0];if(!f)return alert('选择文件');const b=new Uint8Array(await f.arrayBuffer());let s='';for(const x of b)s+=String.fromCharCode(x);try{await api('/api/file',{method:'POST',body:JSON.stringify({name:$('fname').value||f.name,content_b64:btoa(s)})});await refresh()}catch(e){$('msg').textContent=e.message}}
async function refresh(){try{const d=await api('/api/state');$('user').textContent=d.user||'-';$('sid').textContent=d.session_id?('会话 '+d.session_id.slice(0,8)):'';$('turns').innerHTML=(d.turns||[]).map(t=>`<div style="border-top:1px solid #333b4d;padding:8px 0"><b>#${t.seq} ${t.state}</b><div class=muted>你：${(t.input||'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}</div>${t.assistant_message?`<div>Agent：${t.assistant_message.replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]))}</div>`:''}${t.error?`<div style="color:#ff8b8b">${t.error}</div>`:''}</div>`).join('')||'<span class=muted>暂无轮次</span>';$('files').innerHTML=(d.files||[]).map(f=>`<div><a href="/api/file/${encodeURIComponent(f.name)}" download>${f.name}</a> <span class=muted>${f.bytes} bytes · v${f.version||1}</span></div>`).join('')||'<span class=muted>暂无文件</span>'}catch(e){$('turns').textContent=e.message}}
refresh();setInterval(refresh,5000);
</script></body></html>'''


def signed_headers(user):
    ts = str(int(time.time()))
    message = '%s:%s:%s' % (APP_ID, user, ts)
    sig = hmac.new(APP_TOKEN.encode(), message.encode(), hashlib.sha256).hexdigest()
    return {'Authorization': 'Bearer ' + APP_TOKEN,
            'X-AgentOne-End-User': user,
            'X-AgentOne-Timestamp': ts,
            'X-AgentOne-Signature': sig,
            'Content-Type': 'application/json'}


def agentone(method, path, body=None, user=None):
    data = json.dumps(body).encode() if body is not None else None
    headers = signed_headers(user) if user else {'Authorization': 'Bearer ' + APP_TOKEN}
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers=headers)
    try:
        # AgentOne is an internal/private endpoint; do not inherit a desktop
        # HTTP proxy that may reject POST or rewrite paths.
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=120) as r:
            raw = r.read(4 * 1024 * 1024)
            return r.status, raw
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(20000)


def endpoint(path):
    return '/v1/endpoints/%s%s' % (DEPLOYMENT, path)


class Handler(BaseHTTPRequestHandler):
    server_version = 'batch-b-customer-demo/0.1'

    def _json(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _raw(self, code, raw, ctype='application/octet-stream', cookie=None):
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(raw)))
        if cookie:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()
        self.wfile.write(raw)

    def _user(self):
        cookie = SimpleCookie(self.headers.get('Cookie') or '')
        value = cookie.get('demo_user')
        return value.value if value and value.value in DEMO_USERS else None

    def _body(self):
        length = int(self.headers.get('Content-Length') or 0)
        if length > 2 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length) if length else b''
        try:
            return json.loads(raw.decode()) if raw else {}
        except ValueError:
            return {}

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == '/':
            return self._raw(200, INDEX.encode(), 'text/html; charset=utf-8')
        user = self._user()
        if path == '/api/state':
            if not user:
                return self._json(200, {'user': None, 'turns': [], 'files': []})
            sid = SESSIONS.get(user)
            if not sid:
                return self._json(200, {'user': user, 'session_id': None,
                                        'turns': [], 'files': []})
            status, raw = agentone('GET', endpoint('/sessions/' + sid), user=user)
            if status != 200:
                return self._json(status, {'error': raw.decode(errors='replace')})
            data = json.loads(raw)
            status, raw_files = agentone(
                'GET', endpoint('/sessions/%s/files' % sid), user=user)
            files = json.loads(raw_files).get('items', []) if status == 200 else []
            return self._json(200, {'user': user, 'session_id': sid,
                                    'turns': data.get('turns', []),
                                    'files': files})
        if path.startswith('/api/file/'):
            if not user:
                return self._json(401, {'error': 'login required'})
            sid = SESSIONS.get(user)
            if not sid:
                return self._json(404, {'error': 'no session'})
            name = quote(path[len('/api/file/'):])
            status, raw = agentone('GET', endpoint('/sessions/%s/files/%s'
                                                   % (sid, name)), user=user)
            return self._raw(status, raw, 'application/octet-stream')
        if path.startswith('/api/turn/'):
            if not user:
                return self._json(401, {'error': 'login required'})
            sid = SESSIONS.get(user)
            if not sid:
                return self._json(404, {'error': 'no session'})
            status, raw = agentone('GET', endpoint('/sessions/' + sid), user=user)
            if status != 200:
                return self._json(status, {'error': raw.decode(errors='replace')})
            turns = json.loads(raw).get('turns', [])
            want = path.rsplit('/', 1)[-1]
            found = next((t for t in turns if t.get('id') == want), None)
            return self._json(200 if found else 404,
                              found or {'error': 'turn not found'})
        return self._json(404, {'error': 'not found'})

    def do_POST(self):
        path = urlsplit(self.path).path
        if path == '/login':
            query = parse_qs(urlsplit(self.path).query)
            user = (query.get('user') or [''])[0]
            if user not in DEMO_USERS:
                return self._json(400, {'error': 'demo user required'})
            return self._raw(200, b'{"ok":true}', 'application/json',
                             cookie='demo_user=%s; Path=/; HttpOnly; SameSite=Lax' % user)
        user = self._user()
        if not user:
            return self._json(401, {'error': 'login required'})
        if path == '/api/session':
            status, raw = agentone('POST', endpoint('/sessions'),
                                   {'title': 'demo-%s' % user}, user=user)
            if status != 201:
                return self._json(status, {'error': raw.decode(errors='replace')})
            data = json.loads(raw)
            SESSIONS[user] = data['id']
            return self._json(201, data)
        sid = SESSIONS.get(user)
        if not sid:
            return self._json(409, {'error': 'create a session first'})
        body = self._body()
        if path == '/api/turn':
            text = str(body.get('input') or '')
            if not text.strip():
                return self._json(400, {'error': 'input required'})
            status, raw = agentone('POST', endpoint('/sessions/%s/turns' % sid),
                                   {'input': text}, user=user)
            return self._json(status, json.loads(raw) if raw else {})
        if path == '/api/file':
            status, raw = agentone(
                'POST', endpoint('/sessions/%s/files' % sid),
                {'name': str(body.get('name') or ''),
                 'content_b64': str(body.get('content_b64') or '')}, user=user)
            return self._json(status, json.loads(raw) if raw else {})
        return self._json(404, {'error': 'not found'})


def main():
    missing = [name for name, value in (
        ('AGENTONE_BASE_URL', BASE), ('AGENTONE_APP_ID', APP_ID),
        ('AGENTONE_APP_TOKEN', APP_TOKEN),
        ('AGENTONE_DEPLOYMENT_ID', DEPLOYMENT)) if not value]
    if missing:
        raise SystemExit('missing env: ' + ', '.join(missing))
    print('batch B demo listening on http://%s:%d' % (HOST, PORT))
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()


if __name__ == '__main__':
    main()
