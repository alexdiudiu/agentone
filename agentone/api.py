"""Minimal HTTP API + console for the Phase 1 platform."""
import json
import logging
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from provider.task_ledger import Ledger

from . import config
from . import workload_token
from .files import FileWorkspace
from . import model as model_client
from .model import ModelError
from .product import ProductStore, ProductError
from .runtime import get_runtime
from .storage import S3
from .store import PlatformStore
from .vpc import VpcLedger
from .worker import payload_of

log = logging.getLogger("agentone.api")

CONSOLE = r"""<!doctype html>
<html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Agent One</title>
<style>
:root{--bg:#0f1117;--card:#181b24;--fg:#e6e8ee;--muted:#8b93a7;--acc:#4f8cff;--ok:#2ecc71;--bad:#ff5c5c}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.5 -apple-system,Segoe UI,Roboto,sans-serif}
header{padding:16px 20px;border-bottom:1px solid #252a36;display:flex;gap:12px;align-items:center}
h1{font-size:16px;margin:0;font-weight:600}
main{max-width:1100px;margin:20px auto;padding:0 16px;display:grid;gap:16px}
.card{background:var(--card);border:1px solid #252a36;border-radius:10px;padding:16px}
label{color:var(--muted);font-size:12px;display:block;margin:6px 0 4px}
input,select,textarea,button{font:inherit;background:#0f1219;color:var(--fg);border:1px solid #2c3242;border-radius:6px;padding:7px 9px}
button{cursor:pointer;background:#1d2433}button.primary{background:var(--acc);border-color:var(--acc);color:#fff}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:end}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #232836;font-size:13px;vertical-align:top}
th{color:var(--muted);font-weight:500}code{background:#0f1219;padding:1px 5px;border-radius:4px}
pre{background:#0f1219;border:1px solid #232836;border-radius:8px;padding:10px;overflow:auto;max-height:340px;white-space:pre-wrap}
.pill{padding:1px 8px;border-radius:99px;font-size:12px;background:#232836}
.pill.ok{color:var(--ok)}.pill.bad{color:var(--bad)}
.muted{color:var(--muted)}
</style></head><body>
<header><h1>Agent One · Phase 1</h1><span class="muted" id="who"></span></header>
<main>
<div class="card"><div class="row">
  <div style="flex:1"><label>访问令牌</label><input id="token" type="password" placeholder="Bearer token" style="width:100%"></div>
  <button class="primary" onclick="login()">登录</button>
</div></div>

<div class="card"><h3>创建 Agent</h3><div class="row">
  <div><label>名称</label><input id="aname" value="my-agent"></div>
  <div><label>运行时</label><select id="akind"><option value="container">Container</option><option value="cube">microVM (Cube)</option><option value="vm">VM (KubeVirt)</option></select></div>
  <div id="imgwrap"><label>镜像（Container）</label><input id="aimage" placeholder="默认 busybox"></div>
  <div id="tplwrap" style="display:none"><label>模板（Cube）</label><input id="atemplate" placeholder="默认验证模板"></div>
  <button class="primary" onclick="createAgent()">创建</button>
</div></div>

<div class="card"><h3>Agents</h3><table><thead><tr><th>名称</th><th>运行时</th><th>ID</th><th></th></tr></thead><tbody id="agents"></tbody></table></div>

<div class="card"><h3>提交任务</h3><div class="row">
  <div style="flex:1"><label>Agent</label><select id="agent"></select></div>
  <div style="flex:2"><label>命令</label><input id="cmd" value="echo hello-agentone && date" style="width:100%"></div>
  <button class="primary" onclick="submitTask()">提交</button>
</div></div>

<div class="card"><h3>任务</h3><table><thead><tr><th>ID</th><th>Agent</th><th>状态</th><th>运行时</th><th>结果</th><th></th></tr></thead><tbody id="tasks"></tbody></table></div>
<pre id="out" class="muted">输出会显示在这里</pre>
</main>
<script>
let TOKEN=localStorage.getItem('agentone_token')||'';
const $=id=>document.getElementById(id);
function h(t){return String(t??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
async function api(path,opts={}){
  const r=await fetch(path,{...opts,headers:{'Content-Type':'application/json','Authorization':'Bearer '+TOKEN,...(opts.headers||{})}});
  const t=await r.text(); let d; try{d=JSON.parse(t)}catch(e){d={raw:t}}
  if(!r.ok) throw new Error(d.error||r.status); return d;
}
async function login(){
  TOKEN=$('token').value.trim(); localStorage.setItem('agentone_token',TOKEN);
  try{const d=await api('/api/me'); $('who').textContent='已登录：'+d.username; await refresh();}
  catch(e){$('out').textContent='登录失败：'+e.message}
}
function toggleKind(){
  const cube=$('akind').value!=='container';
  $('imgwrap').style.display=cube?'none':'block'; $('tplwrap').style.display=cube?'block':'none';
}
$('akind').onchange=toggleKind;
async function createAgent(){
  const body={name:$('aname').value,runtime_kind:$('akind').value,spec:{}};
  if(body.runtime_kind==='container'&&$('aimage').value) body.spec.image=$('aimage').value;
  if(body.runtime_kind!=='container'&&$('atemplate').value) body.spec.template=$('atemplate').value;
  try{await api('/api/agents',{method:'POST',body:JSON.stringify(body)}); await refresh();}catch(e){$('out').textContent=e.message}
}
async function delAgent(id){if(!confirm('删除该 Agent？'))return;try{await api('/api/agents/'+id,{method:'DELETE'});await refresh()}catch(e){$('out').textContent=e.message}}
async function submitTask(){
  try{const d=await api('/api/agents/'+$('agent').value+'/tasks',{method:'POST',body:JSON.stringify({command:$('cmd').value})});
    $('out').textContent='已提交任务 '+d.id; await refresh();}catch(e){$('out').textContent=e.message}
}
async function cancelTask(id){try{await api('/api/tasks/'+id+'/cancel',{method:'POST'});await refresh()}catch(e){$('out').textContent=e.message}}
async function showTask(id){
  try{const d=await api('/api/tasks/'+id); $('out').textContent=JSON.stringify(d,null,2);}catch(e){$('out').textContent=e.message}
}
async function showLogs(id){
  try{const d=await api('/api/tasks/'+id+'/logs'); $('out').textContent=(d.logs||'')||JSON.stringify(d.result||{},null,2);}catch(e){$('out').textContent=e.message}
}
async function refresh(){
  if(!TOKEN) return;
  try{
    const a=await api('/api/agents'), t=await api('/api/tasks');
    $('agents').innerHTML=a.items.map(x=>`<tr><td>${h(x.name)}</td><td>${h(x.runtime_kind)}</td><td><code>${h(x.id)}</code></td><td><button onclick="delAgent('${x.id}')">删除</button></td></tr>`).join('');
    $('agent').innerHTML=a.items.map(x=>`<option value="${x.id}">${h(x.name)} (${h(x.runtime_kind)})</option>`).join('');
    $('tasks').innerHTML=t.items.map(x=>`<tr><td><code>${h(x.id.slice(0,8))}</code></td><td>${h(x.agent_id||'')}</td><td><span class="pill">${h(x.state)}</span></td><td>${h(x.runtime_kind||'')}</td><td>${x.exit_code==null?'':('exit '+x.exit_code)}</td><td><button onclick="showTask('${x.id}')">详情</button> <button onclick="showLogs('${x.id}')">输出</button> ${x.state==='RUNNING'||x.state==='QUEUED'?`<button onclick="cancelTask('${x.id}')">取消</button>`:''}</td></tr>`).join('');
  }catch(e){}
}
$('token').value=TOKEN; toggleKind(); refresh(); setInterval(refresh,3000);
</script></body></html>"""


def _job_view(job):
    payload = payload_of(job)
    result = job.get("result") or {}
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except ValueError:
            result = {}
    return {
        "id": job["id"],
        "agent_id": payload.get("agent_id"),
        "runtime_kind": job.get("runtime_kind") or payload.get("runtime_kind"),
        "state": job["state"],
        "attempts": job["attempts"],
        "runtime_ref": job.get("runtime_ref"),
        "runtime_state": job.get("runtime_state"),
        "release_state": job.get("release_state"),
        "last_error": job.get("last_error"),
        "exit_code": result.get("exit_code"),
        "result": result,
    }


class Handler(BaseHTTPRequestHandler):
    ledger = None
    store = None
    server_version = "agentone/1"

    def log_message(self, fmt, *args):
        log.info("%s %s", self.address_string(), fmt % args)

    # ------------------------------------------------------------- plumbing
    def _send(self, code, obj, content_type="application/json"):
        body = obj if isinstance(obj, bytes) else json.dumps(
            obj, default=str, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode())
        except ValueError:
            return {}

    def _user(self):
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            return None
        return self.store.user_by_token(header[7:].strip())

    def _principal(self):
        """User token (full tenant) or short-lived workload token (prefixes)."""
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            return None
        token = header[7:].strip()
        user = self.store.user_by_token(token)
        if user:
            return {"kind": "user", "user": user, "tenant": user["id"]}
        payload = workload_token.verify(config.WORKLOAD_KEY, token)
        if payload and workload_token.active(self.ledger.get, payload):
            return {"kind": "workload", "tenant": payload["t"],
                    "agent": payload["a"], "prefixes": payload["p"],
                    "resources": payload["r"], "payload": payload}
        return None

    def _data_allowed(self, principal, resource, path):
        if principal["kind"] == "user":
            return True
        return workload_token.allows(principal["payload"], resource, path)

    # ------------------------------------------------------------- objects/files
    def _bucket(self, principal):
        return "agentone-u-" + principal["tenant"].replace("-", "")[:12]

    def _scope(self, principal, resource, raw, list_mode=False):
        """Return (normalized, in_scope_path) or None.

        Users keep full-tenant access; workload tokens are normalized first,
        then checked against a directory boundary, so ``agents/a`` never
        authorizes ``agents/ab`` and traversal forms are rejected.
        """
        try:
            if resource == "files":
                norm = workload_token.normalize_path(raw, allow_empty=list_mode)
            else:
                norm = workload_token.normalize_key(raw) if str(raw or "") else ""
                if list_mode:
                    norm = norm.rstrip("/")
                elif not norm:
                    return None
        except ValueError:
            return None
        if principal["kind"] == "user":
            return norm
        root = principal["prefixes"][0].rstrip("/")
        if not norm:
            return principal["prefixes"][0] if resource == "objects" else root
        if norm == root:
            return principal["prefixes"][0] if resource == "objects" else norm
        if workload_token.allows(principal["payload"], resource, norm):
            return norm
        return None

    def _objects_get(self, principal):
        bucket = self._bucket(principal)
        self.s3.ensure_bucket(bucket)
        from urllib.parse import parse_qs, unquote, urlsplit
        prefix = ""
        if "?" in self.path:
            prefix = unquote((parse_qs(urlsplit(self.path).query).get("prefix") or [""])[0])
        base = self.path.split("?", 1)[0]
        raw_key = unquote(base[len("/api/objects/"):] if base.startswith("/api/objects/") else "")
        if principal["kind"] == "workload":
            if raw_key:
                key = self._scope(principal, "objects", raw_key)
                if key is None:
                    return self._send(403, {"error": "outside workload credential scope"})
            else:
                key = ""
                prefix = self._scope(principal, "objects", prefix, list_mode=True)
                if prefix is None:
                    return self._send(403, {"error": "outside workload credential scope"})
        else:
            key = raw_key
        if not key:
            return self._send(200, {"bucket": bucket, "items": self.s3.list(bucket, prefix)})
        data = self.s3.get(bucket, key)
        if data is None:
            return self._send(404, {"error": "object not found"})
        return self._send(200, data, "application/octet-stream")

    def _objects_put(self, principal):
        bucket = self._bucket(principal)
        self.s3.ensure_bucket(bucket)
        from urllib.parse import unquote
        raw = unquote(self.path[len("/api/objects/"):])
        if not raw:
            return self._send(400, {"error": "key required"})
        key = self._scope(principal, "objects", raw)
        if key is None:
            return self._send(403, {"error": "outside workload credential scope"})
        data = self._raw_body(1048576)
        self.s3.put(bucket, key, data)
        return self._send(200, {"bucket": bucket, "key": key, "size": len(data)})

    def _objects_delete(self, principal):
        from urllib.parse import unquote
        raw = unquote(self.path[len("/api/objects/"):])
        key = self._scope(principal, "objects", raw)
        if key is None:
            return self._send(403, {"error": "outside workload credential scope"})
        self.s3.delete(self._bucket(principal), key)
        return self._send(200, {"deleted": True})

    def _files_get(self, principal):
        from urllib.parse import unquote
        raw = unquote(self.path[len("/api/files"):].lstrip("/"))
        if not raw:
            if principal["kind"] == "workload":
                base = principal["prefixes"][0].rstrip("/")
                return self._send(200, {"items": self.files.list_tree(
                    principal["tenant"], base)})
            return self._send(200, {"items": self.files.list(principal["tenant"])})
        path = self._scope(principal, "files", raw)
        if path is None:
            return self._send(403, {"error": "outside workload credential scope"})
        return self._send(200, {"path": path,
                                "content": self.files.read(principal["tenant"], path)})

    def _files_in_scope(self, principal, base):
        # files.list is an `ls -laR /files` capture; keep only directory
        # sections whose path is at or below the token's prefix directory.
        text = str(self.files.list(principal["tenant"]) or "")
        out, keep = [], False
        for line in text.splitlines():
            if line.startswith("/files") and line.endswith(":"):
                directory = line[1:-1]
                keep = directory == base or directory.startswith(base + "/")
                if keep:
                    out.append(line)
                continue
            if keep:
                out.append(line)
        return "\n".join(out)

    def _files_put(self, principal):
        from urllib.parse import unquote
        raw = unquote(self.path[len("/api/files/"):])
        if not raw:
            return self._send(400, {"error": "path required"})
        path = self._scope(principal, "files", raw)
        if path is None:
            return self._send(403, {"error": "outside workload credential scope"})
        content = self._raw_body(65536).decode(errors="replace")
        return self._send(200, {"result": self.files.write(principal["tenant"], path, content)})

    def _files_delete(self, principal):
        from urllib.parse import unquote
        raw = unquote(self.path[len("/api/files/"):])
        path = self._scope(principal, "files", raw)
        if path is None:
            return self._send(403, {"error": "outside workload credential scope"})
        return self._send(200, {"result": self.files.delete(principal["tenant"], path)})

    # ---------------------------------------------------------- endpoint API
    def _endpoint_auth(self):
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            return None
        match = re.match(r"^/v1/endpoints/([0-9a-f-]+)(/.*)?$", self.path.split("?", 1)[0])
        if not match:
            return None
        return self.product.deployment_by_token(match.group(1), header[7:].strip())

    def _endpoint_get(self):
        dep = self._endpoint_auth()
        if not dep:
            return self._send(401, {"error": "invalid endpoint token"})
        match = re.match(r"^/v1/endpoints/([0-9a-f-]+)/sessions/([0-9a-f-]+)$",
                         self.path.split("?", 1)[0])
        if not match:
            return self._send(404, {"error": "not found"})
        session = self.product.get_session(dep["owner_id"], match.group(2))
        if not session or session["deployment_id"] != dep["id"]:
            return self._send(404, {"error": "session not found"})
        return self._send(200, {"session": session,
                                "turns": self.product.list_turns(dep["owner_id"], session["id"])})

    def _endpoint_post(self):
        dep = self._endpoint_auth()
        if not dep:
            return self._send(401, {"error": "invalid endpoint token"})
        body = self._body()
        base = re.match(r"^/v1/endpoints/([0-9a-f-]+)(.*)$", self.path.split("?", 1)[0])
        rest = base.group(2) if base else ""
        if rest == "/sessions":
            try:
                session = self.product.create_session(dep["owner_id"], dep["id"],
                                                      str(body.get("title") or "endpoint session"))
                self.product.audit(dep["owner_id"], "endpoint", "session.create",
                                   "session:" + session["id"])
                return self._send(201, session)
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})
        match = re.match(r"^/sessions/([0-9a-f-]+)/turns$", rest)
        if match:
            session = self.product.get_session(dep["owner_id"], match.group(1))
            if not session or session["deployment_id"] != dep["id"]:
                return self._send(404, {"error": "session not found"})
            text_input = str(body.get("input") or "")
            if not text_input.strip() or len(text_input.encode()) > 4096:
                return self._send(400, {"error": "input required (<=4096 bytes)"})
            agent = self.store.get_agent(dep["owner_id"], session["agent_id"])
            if not agent:
                return self._send(409, {"error": "agent unavailable"})
            if not self.product.check_quota(dep["owner_id"], "turns_per_session",
                                            session_id=session["id"]):
                return self._send(429, {"error": "turn quota exceeded"})
            try:
                turn = self.product.create_turn(dep["owner_id"], session["id"], text_input)
                try:
                    job_id = self._enqueue_turn({"id": dep["owner_id"], "username": "endpoint"},
                                                agent, session, turn["id"])
                except ProductError as exc:
                    self.product.finish_turn(turn["id"], "FAILED", error=str(exc)[:500])
                    raise
                return self._send(201, {"id": turn["id"], "job_id": job_id,
                                        "seq": turn["seq"]})
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})
        return self._send(404, {"error": "not found"})

    # ------------------------------------------------------------- product
    SAFE_FILE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
    MAX_WORKSPACE_FILE = 512 * 1024

    def _is_admin(self, user):
        return bool(user) and user.get("role") == "admin"

    def _agent(self, user, agent_id):
        agent = self.store.get_agent(user["id"], agent_id)
        if not agent:
            raise ProductError("agent not found")
        return agent

    def _session_prefix(self, agent_id, session_id):
        return "agents/%s/sessions/%s" % (agent_id, session_id)

    def _workspace_path(self, agent_id, session_id, name):
        if not self.SAFE_FILE.match(str(name or "")) or ".." in name:
            raise ProductError("invalid file name")
        return self._session_prefix(agent_id, session_id) + "/" + name

    def _versioned_workspace_path(self, agent_id, session_id, name, version):
        if not self.SAFE_FILE.match(str(name or "")) or ".." in name:
            raise ProductError("invalid file name")
        return (self._session_prefix(agent_id, session_id)
                + "/versions/%d/" % int(version) + name)

    def _read_workspace(self, owner, agent_id, session_id, name, version=None):
        if version is None:
            path = self._workspace_path(agent_id, session_id, name)
        else:
            path = self._versioned_workspace_path(agent_id, session_id, name, version)
        return self.files.read(owner, path)

    def _write_workspace(self, owner, agent_id, session_id, name, data, version=None):
        if version is None:
            path = self._workspace_path(agent_id, session_id, name)
        else:
            path = self._versioned_workspace_path(agent_id, session_id, name, version)
        result = self.files.write(owner, path,
                                  data.decode("utf-8") if isinstance(data, bytes) else data)
        if "OK" not in str(result):
            raise ProductError("workspace write failed")

    def _enqueue_turn(self, user, agent, session, turn_id):
        existing = self.product.get_turn(turn_id)
        if existing and existing.get("job_id"):
            return existing["job_id"]
        version = self.product.get_version(user["id"], session["version_id"])
        if not version:
            raise ProductError("session version missing")
        if not self.product.check_quota(user["id"], "turns_per_session",
                                        session_id=session["id"]):
            raise ProductError("turn quota exceeded")
        payload = {
            "kind": "agent_turn",
            "agent_id": agent["id"],
            "session_id": session["id"],
            "turn_id": turn_id,
            "version_id": version["id"],
            "runtime_kind": version["runtime_kind"],
            "data_prefix": self._session_prefix(agent["id"], session["id"]) + "/",
        }
        spec = agent.get("spec") or {}
        if isinstance(spec, str):
            try:
                spec = json.loads(spec)
            except ValueError:
                spec = {}
        if spec.get("vpc_id"):
            payload["vpc_id"] = spec["vpc_id"]
        if version["runtime_kind"] == "container":
            payload["image"] = config.AGENT_IMAGE
        else:
            if version["runtime_kind"] == "cube" and spec.get("template"):
                payload["template"] = spec["template"]
            if version["runtime_kind"] == "vm" and spec.get("image"):
                payload["image"] = spec["image"]
        job_id = self.ledger.enqueue("agent_turn", payload,
                                     idempotency_key=turn_id, tenant=user["id"])
        self.product.attach_turn_job(turn_id, job_id)
        self.product.create_execution({"id": turn_id}, job_id,
                                      version["runtime_kind"], version["id"])
        self.product.record_usage(user["id"], "turn", 1, "turn",
                                  agent_id=agent["id"], session_id=session["id"],
                                  execution_id=job_id)
        self.product.audit(user["id"], user["username"], "turn.enqueue",
                           "turn:" + turn_id, {"job": job_id})
        return job_id

    def _job_context(self, principal):
        job = principal["payload"]["j"]
        turn = self.product.turn_by_job(job)
        if not turn or turn["state"] not in ("QUEUED", "RUNNING", "RECOVERING"):
            raise ProductError("turn is not active")
        session = self.product.get_session(turn["owner_id"], turn["session_id"])
        if not session:
            raise ProductError("session missing")
        version = self.product.get_version(session["owner_id"], session["version_id"])
        if not version:
            raise ProductError("version missing")
        return job, turn, session, version

    def _upload_completion_files(self, turn, session, files):
        if not isinstance(files, dict) or len(files) > 64:
            raise ProductError("invalid workspace commit")
        total = 0
        current = {f["name"]: f for f in self.product.turn_files(session["id"])}
        existing = set(current)
        for name, encoded in files.items():
            if not self.SAFE_FILE.match(str(name or "")) or ".." in name:
                raise ProductError("invalid file name")
            try:
                import base64 as _b64
                raw = _b64.b64decode(encoded, validate=True)
            except Exception:
                raise ProductError("invalid file content")
            if len(raw) > self.MAX_WORKSPACE_FILE or total + len(raw) > 4 * 1024 * 1024:
                raise ProductError("workspace commit too large")
            if name not in existing and not self.product.check_quota(
                    turn["owner_id"], "files_per_session", session_id=session["id"]):
                raise ProductError("workspace file quota exceeded")
            increment = len(raw) - (current[name]["bytes"] if name in current else 0)
            if increment > 0 and not self.product.check_quota(
                    turn["owner_id"], "session_bytes", increment=increment,
                    session_id=session["id"]):
                raise ProductError("workspace quota exceeded")
            total += len(raw)
            artifact = name.endswith(".md") or name not in existing
            meta = self.product.commit_file(turn["owner_id"], session["id"],
                                            name, raw, artifact=artifact)
            self._write_workspace(turn["owner_id"], session["agent_id"],
                                  session["id"], name, raw)
            self._write_workspace(turn["owner_id"], session["agent_id"],
                                  session["id"], name, raw,
                                  version=meta["version"])

    def _raw_body(self, limit):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            return b""
        return self.rfile.read(length)

    def do_PUT(self):
        principal = self._principal()
        if principal is None:
            return self._send(401, {"error": "unauthorized"})
        if self.path.startswith("/api/objects/"):
            return self._objects_put(principal)
        if self.path.startswith("/api/files/"):
            return self._files_put(principal)
        return self._send(404, {"error": "not found"})

    # ------------------------------------------------------------------ GET
    def do_GET(self):
        if self.path in ("/", "/index.html", "/ui", "/ui/"):
            try:
                from pathlib import Path
                html = (Path(__file__).with_name("web") / "index.html").read_text()
            except Exception:
                return self._send(500, {"error": "ui not available"})
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if self.path == "/legacy":
            return self._send(200, CONSOLE.encode(), "text/html; charset=utf-8")
        if self.path == "/health":
            return self._send(200, {"status": "ok"})

        if self.path.startswith("/v1/endpoints/"):
            return self._endpoint_get()

        principal = self._principal()
        if principal is None and self.path.startswith("/api/"):
            return self._send(401, {"error": "unauthorized"})
        user = (principal.get("user")
                if principal and principal["kind"] == "user" else None)

        # Data API: available to user tokens and to scoped workload tokens.
        if self.path.startswith("/api/objects"):
            return self._objects_get(principal)
        if self.path.startswith("/api/files"):
            return self._files_get(principal)
        if user is None and not self.path.startswith("/api/runtime/"):
            return self._send(403, {"error": "workload credential cannot use this API"})

        if self.path == "/api/runtime/bootstrap":
            if principal["kind"] != "workload":
                return self._send(403, {"error": "workload credential required"})
            try:
                from pathlib import Path
                code = Path(__file__).with_name("guest_bootstrap.py").read_text()
            except Exception:
                return self._send(500, {"error": "bootstrap unavailable"})
            return self._send(200, code.encode(), "text/plain; charset=utf-8")
        if self.path == "/api/runtime/context":
            if principal["kind"] != "workload":
                return self._send(403, {"error": "workload credential required"})
            try:
                job, turn, session, version = self._job_context(principal)
            except ProductError as exc:
                return self._send(409, {"error": str(exc)})
            history = []
            checkpoint = None
            for h in self.product.list_turns(turn["owner_id"], session["id"]):
                if h["state"] == "SUCCEEDED" and h["seq"] < turn["seq"]:
                    history.append({"role": "user", "content": {"text": h["input"]}})
                    history.append({"role": "assistant", "content": h["assistant_message"]})
                    if h.get("checkpoint") is not None:
                        checkpoint = h["checkpoint"]
            files = []
            file_bytes = 0
            for item in self.product.turn_files(session["id"]):
                try:
                    content = self._read_workspace(turn["owner_id"], session["agent_id"],
                                                   session["id"], item["name"])
                except Exception:
                    continue
                raw = str(content).encode()
                file_bytes += len(raw)
                if file_bytes > 4 * 1024 * 1024:
                    return self._send(409, {"error": "session workspace exceeds turn context limit"})
                files.append({"name": item["name"], "artifact": item["artifact"],
                              "content_b64": __import__("base64").b64encode(raw).decode()})
            payload = {"mode": "configured" if version["mode"] == "configured" else "byo",
                       "system_prompt": version["system_prompt"], "source": version["source"],
                       "input": turn["input"], "history": history,
                       "checkpoint": checkpoint, "files": files,
                       "execution": job, "version_id": version["id"],
                       "workspace": {"path": "/tmp/agentone-workspace",
                                     "revision": session["revision"]}}
            return self._send(200, payload)
        if self.path == "/api/me":
            return self._send(200, {"id": user["id"], "username": user["username"],
                                    "role": user.get("role")})
        if self.path == "/api/admin/users":
            if not self._is_admin(user):
                return self._send(403, {"error": "admin required"})
            return self._send(200, {"items": self.store.list_users()})
        if self.path == "/api/admin/audit":
            if not self._is_admin(user):
                return self._send(403, {"error": "admin required"})
            return self._send(200, {"items": self.product.recent_audit(None)})
        match = re.match(r"^/api/agents/([0-9a-f-]+)/draft$", self.path)
        if match:
            try:
                self._agent(user, match.group(1))
                return self._send(200, {"draft": self.product.get_draft(user["id"], match.group(1))})
            except ProductError as exc:
                return self._send(404, {"error": str(exc)})
        match = re.match(r"^/api/agents/([0-9a-f-]+)/versions$", self.path)
        if match:
            try:
                self._agent(user, match.group(1))
            except ProductError as exc:
                return self._send(404, {"error": str(exc)})
            return self._send(200, {"items": self.product.list_versions(user["id"], match.group(1))})
        match = re.match(r"^/api/agents/([0-9a-f-]+)/publications$", self.path)
        if match:
            return self._send(200, {"items": self.product.list_publications(user["id"], match.group(1))})
        match = re.match(r"^/api/agents/([0-9a-f-]+)/deployments$", self.path)
        if match:
            return self._send(200, {"items": self.product.list_deployments(user["id"], match.group(1))})
        match = re.match(r"^/api/deployments/([0-9a-f-]+)$", self.path)
        if match:
            d = self.product.get_deployment(user["id"], match.group(1))
            return self._send(200, d) if d else self._send(404, {"error": "deployment not found"})
        match = re.match(r"^/api/deployments/([0-9a-f-]+)/sessions$", self.path)
        if match:
            d = self.product.get_deployment(user["id"], match.group(1))
            if not d:
                return self._send(404, {"error": "deployment not found"})
            return self._send(200, {"items": [s for s in self.product.list_sessions(user["id"])
                                              if s["deployment_id"] == match.group(1)]})
        if self.path == "/api/sessions":
            return self._send(200, {"items": self.product.list_sessions(user["id"])})
        if self.path == "/api/deployments":
            return self._send(200, {"items": self.product.list_deployments(user["id"])})
        match = re.match(r"^/api/sessions/([0-9a-f-]+)$", self.path)
        if match:
            s = self.product.get_session(user["id"], match.group(1))
            return self._send(200, s) if s else self._send(404, {"error": "session not found"})
        match = re.match(r"^/api/sessions/([0-9a-f-]+)/turns$", self.path)
        if match:
            s = self.product.get_session(user["id"], match.group(1))
            if not s:
                return self._send(404, {"error": "session not found"})
            return self._send(200, {"items": self.product.list_turns(user["id"], match.group(1))})
        match = re.match(r"^/api/sessions/([0-9a-f-]+)/files$", self.path)
        if match:
            return self._send(200, {"items": self.product.list_files(user["id"], match.group(1))})
        match = re.match(
            r"^/api/sessions/([0-9a-f-]+)/files/([A-Za-z0-9][A-Za-z0-9_.-]{0,63})/versions$",
            self.path)
        if match:
            session = self.product.get_session(user["id"], match.group(1))
            if not session:
                return self._send(404, {"error": "session not found"})
            return self._send(200, {"items": self.product.list_file_versions(
                user["id"], session["id"], match.group(2))})
        match = re.match(
            r"^/api/sessions/([0-9a-f-]+)/files/([A-Za-z0-9][A-Za-z0-9_.-]{0,63})/versions/([0-9]+)$",
            self.path)
        if match:
            session = self.product.get_session(user["id"], match.group(1))
            if not session:
                return self._send(404, {"error": "session not found"})
            version = int(match.group(3))
            meta = self.product.file_version(user["id"], session["id"],
                                             match.group(2), version)
            if not meta:
                return self._send(404, {"error": "file version not found"})
            data = self._read_workspace(user["id"], session["agent_id"],
                                        session["id"], match.group(2),
                                        version=version)
            return self._send(200, data.encode() if isinstance(data, str) else data,
                              "application/octet-stream")
        match = re.match(r"^/api/sessions/([0-9a-f-]+)/files/([A-Za-z0-9][A-Za-z0-9_.-]{0,63})$", self.path)
        if match:
            s = self.product.get_session(user["id"], match.group(1))
            if not s or not self.product.file(user["id"], s["id"], match.group(2)):
                return self._send(404, {"error": "file not found"})
            data = self._read_workspace(user["id"], s["agent_id"], s["id"], match.group(2))
            return self._send(200, data.encode() if isinstance(data, str) else data,
                              "application/octet-stream")
        match = re.match(r"^/api/turns/([0-9a-f-]+)$", self.path)
        if match:
            t = self.product.get_turn(match.group(1))
            if not t or t["owner_id"] != user["id"]:
                return self._send(404, {"error": "turn not found"})
            if t.get("job_id"):
                t["execution"] = self.product.execution_by_job(t["job_id"])
            return self._send(200, t)
        if self.path == "/api/usage":
            return self._send(200, self.product.usage(user["id"]))
        if self.path == "/api/model-status":
            return self._send(200, {"configured": bool(config.MODEL_KEY and config.MODEL_BASE_URL and config.MODEL_NAME),
                                    "model": config.MODEL_NAME or "",
                                    "base_url": config.MODEL_BASE_URL or ""})
        if self.path == "/api/product-sample":
            try:
                from pathlib import Path
                code = (Path(__file__).with_name("samples") / "byo_csv_agent.py").read_text()
            except Exception:
                return self._send(500, {"error": "sample unavailable"})
            return self._send(200, {"source": code})
        if self.path == "/api/agents":
            items = [{"id": a["id"], "name": a["name"],
                      "runtime_kind": a["runtime_kind"], "spec": a["spec"]}
                     for a in self.store.list_agents(user["id"])]
            return self._send(200, {"items": items})
        if self.path == "/api/tasks":
            jobs = [j for j in self.ledger.list_jobs(tenant=user["id"], limit=200)]
            return self._send(200, {"items": [_job_view(j) for j in jobs]})

        match = re.match(r"^/api/vpcs/([0-9a-f-]+)/grants$", self.path)
        if match:
            try:
                return self._send(200, {"items": self.vpcs.list_grants(user["id"], match.group(1))})
            except Exception:
                return self._send(404, {"error": "vpc not found"})
        if self.path.startswith("/api/vpcs"):
            return self._send(200, {"items": self.vpcs.list(user["id"])})
        if self.path.startswith("/api/templates"):
            return self._send(200, {"items": self.store.list_templates(user["id"])})

        match = re.match(r"^/api/tasks/([0-9a-f-]+)(/logs)?$", self.path)
        if match:
            job = self.ledger.get(match.group(1))
            if not job or job["tenant"] != user["id"]:
                return self._send(404, {"error": "task not found"})
            if match.group(2):
                return self._send(200, self._logs(job))
            return self._send(200, _job_view(job))

        match = re.match(r"^/api/agents/([0-9a-f-]+)$", self.path)
        if match:
            agent = self.store.get_agent(user["id"], match.group(1))
            if not agent:
                return self._send(404, {"error": "agent not found"})
            return self._send(200, agent)
        return self._send(404, {"error": "not found"})

    def _logs(self, job):
        payload = payload_of(job)
        kind = job.get("runtime_kind") or payload.get("runtime_kind") or "container"
        result = job.get("result") or {}
        if isinstance(result, str):
            try:
                result = json.loads(result)
            except ValueError:
                result = {}
        text = ""
        if job.get("runtime_ref"):
            try:
                text = get_runtime(kind, payload).logs(job["runtime_ref"]) or ""
            except Exception:
                text = ""
        if not text:
            text = (result.get("stdout") or "") + (result.get("stderr") or "")
        return {"logs": text, "result": result, "state": job["state"]}

    # ----------------------------------------------------------------- POST
    def do_POST(self):
        if self.path == "/api/login":
            body = self._body()
            user = self.store.user_by_token(str(body.get("token") or ""))
            if not user:
                return self._send(401, {"error": "invalid token"})
            return self._send(200, {"id": user["id"], "username": user["username"]})

        if self.path == "/api/data/token":
            principal = self._principal()
            if not principal or principal["kind"] != "workload":
                return self._send(401, {"error": "workload credential required"})
            token = workload_token.issue(
                config.WORKLOAD_KEY, principal["tenant"], principal["agent"],
                principal["payload"]["j"], ttl=config.WORKLOAD_TOKEN_TTL,
                prefixes=principal["prefixes"],
                resources=principal["resources"])
            return self._send(200, {
                "token": token, "expires_in": config.WORKLOAD_TOKEN_TTL,
                "prefix": principal["prefixes"][0],
                "data_url": config.DATA_API_URL})

        if self.path == "/api/runtime/model":
            principal = self._principal()
            if not principal or principal["kind"] != "workload":
                return self._send(403, {"error": "workload credential required"})
            try:
                job, turn, session, version = self._job_context(principal)
            except ProductError as exc:
                return self._send(409, {"error": str(exc)})
            body = self._body()
            execution = self.product.execution_by_job(job)
            if execution and execution["model_calls"] >= 6:
                return self._send(429, {"error": "model call budget exhausted"})
            try:
                result = model_client.invoke(
                    body.get("messages") or [], body.get("system") or "",
                    body.get("tools") or [], max_tokens=2048)
            except ModelError as exc:
                self.product.audit(session["owner_id"], "workload", "model.denied",
                                   "turn:" + turn["id"], {"error": str(exc)})
                return self._send(503, {"error": str(exc)})
            usage = result.get("usage") or {}
            self.product.update_execution(
                job, model_calls=1, input_tokens=int(usage.get("input_tokens") or 0),
                output_tokens=int(usage.get("output_tokens") or 0))
            self.product.record_usage(
                session["owner_id"], "model_call", 1, "call",
                agent_id=session["agent_id"], session_id=session["id"],
                execution_id=job, detail={"version": version["id"],
                                          "input_tokens": usage.get("input_tokens", 0),
                                          "output_tokens": usage.get("output_tokens", 0)})
            return self._send(200, result)

        if self.path == "/api/runtime/complete":
            principal = self._principal()
            if not principal or principal["kind"] != "workload":
                return self._send(403, {"error": "workload credential required"})
            try:
                job, turn, session, version = self._job_context(principal)
            except ProductError as exc:
                return self._send(409, {"error": str(exc)})
            body = self._body()
            if body.get("state") == "SUCCEEDED":
                try:
                    self._upload_completion_files(turn, session, body.get("files") or {})
                    if not self.product.finish_turn(
                            turn["id"], "SUCCEEDED",
                            assistant_message=str(body.get("assistant_message") or ""),
                            result=body.get("result") or {},
                            checkpoint=body.get("checkpoint")):
                        return self._send(409, {"error": "turn is already terminal"})
                    self.product.update_execution(job, state="SUCCEEDED")
                    self.product.audit(session["owner_id"], "workload", "turn.succeeded",
                                       "turn:" + turn["id"])
                    return self._send(200, {"ok": True})
                except ProductError as exc:
                    if self.product.finish_turn(turn["id"], "FAILED", error=str(exc)):
                        self.product.update_execution(job, state="FAILED")
                    return self._send(400, {"error": str(exc)})
            error = str(body.get("error") or "turn failed")[:500]
            if not self.product.finish_turn(turn["id"], "FAILED", error=error):
                return self._send(409, {"error": "turn is already terminal"})
            self.product.update_execution(job, state="FAILED")
            self.product.audit(session["owner_id"], "workload", "turn.failed",
                               "turn:" + turn["id"], {"error": error})
            return self._send(200, {"ok": True})

        if self.path.startswith("/v1/endpoints/"):
            return self._endpoint_post()

        user = self._user()
        if user is None:
            return self._send(401, {"error": "unauthorized"})

        if self.path == "/api/admin/users":
            if not self._is_admin(user):
                return self._send(403, {"error": "admin required"})
            body = self._body()
            username = str(body.get("username") or "").strip()
            role = str(body.get("role") or "user")
            token = str(body.get("token") or "")
            if not username or role not in ("user", "admin"):
                return self._send(400, {"error": "username and role=user|admin required"})
            if not token:
                import secrets as _secrets
                token = _secrets.token_urlsafe(24)
            try:
                uid = self.store.create_user(username, token, role)
            except ValueError as exc:
                return self._send(409, {"error": str(exc)})
            self.product.audit(user["id"], user["username"], "admin.user.create",
                               "user:" + username, {"role": role})
            return self._send(201, {"id": uid, "username": username, "role": role,
                                    "token": token})

        match = re.match(r"^/api/agents/([0-9a-f-]+)/draft$", self.path)
        if match:
            try:
                agent = self._agent(user, match.group(1))
                body = self._body()
                mode = str(body.get("mode") or "configured")
                runtime_kind = str(body.get("runtime_kind") or agent["runtime_kind"])
                if runtime_kind not in ("container", "cube", "vm"):
                    return self._send(400, {"error": "runtime_kind=container|cube|vm"})
                draft_id = self.product.save_draft(
                    user["id"], agent["id"], mode, runtime_kind,
                    system_prompt=str(body.get("system_prompt") or ""),
                    source=str(body.get("source") or ""),
                    dependency_profile=str(body.get("dependency_profile") or "stdlib-v1"),
                    model_connection_id=body.get("model_connection_id"))
                self.product.audit(user["id"], user["username"], "draft.save",
                                   "agent:" + agent["id"], {"mode": mode})
                return self._send(200, {"id": draft_id})
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})

        match = re.match(r"^/api/agents/([0-9a-f-]+)/debug$", self.path)
        if match:
            try:
                agent = self._agent(user, match.group(1))
                result = self.product.debug_session(user["id"], agent["id"])
                self.product.audit(user["id"], user["username"], "debug.session",
                                   "agent:" + agent["id"], {"session": result["session_id"]})
                return self._send(201, result)
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})

        match = re.match(r"^/api/agents/([0-9a-f-]+)/versions$", self.path)
        if match:
            try:
                agent = self._agent(user, match.group(1))
                draft = self.product.get_draft(user["id"], agent["id"])
                if not draft:
                    return self._send(400, {"error": "save a draft first"})
                if not self.product.check_quota(user["id"], "versions_per_agent",
                                                agent_id=agent["id"]):
                    return self._send(429, {"error": "version quota exceeded"})
                version = self.product.create_version(
                    user["id"], agent["id"], draft["mode"], draft["runtime_kind"],
                    draft["system_prompt"], draft["source"],
                    draft["dependency_profile"], draft["model_connection_id"])
                self.product.audit(user["id"], user["username"], "version.create",
                                   "agent:" + agent["id"], {"version": version["id"]})
                return self._send(201, version)
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})

        match = re.match(r"^/api/agents/([0-9a-f-]+)/publications$", self.path)
        if match:
            try:
                body = self._body()
                result = self.product.publish(user["id"], match.group(1),
                                              str(body.get("version_id") or ""))
                self.product.audit(user["id"], user["username"], "publication.create",
                                   "agent:" + match.group(1), result)
                return self._send(201, result)
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})

        match = re.match(r"^/api/agents/([0-9a-f-]+)/deployments$", self.path)
        if match:
            try:
                body = self._body()
                result = self.product.deploy(
                    user["id"], match.group(1), str(body.get("publication_id") or ""),
                    str(body.get("name") or "service"))
                self.product.audit(user["id"], user["username"], "deployment.create",
                                   "agent:" + match.group(1), {"deployment": result["id"]})
                return self._send(201, result)
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})

        match = re.match(r"^/api/deployments/([0-9a-f-]+)$", self.path)
        if match:
            try:
                body = self._body()
                action = str(body.get("action") or "")
                if action == "switch":
                    version_id = self.product.switch_deployment(
                        user["id"], match.group(1), str(body.get("publication_id") or ""))
                    self.product.audit(user["id"], user["username"], "deployment.switch",
                                       "deployment:" + match.group(1), {"version": version_id})
                    return self._send(200, {"version_id": version_id})
                return self._send(400, {"error": "action=switch required"})
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})

        match = re.match(r"^/api/deployments/([0-9a-f-]+)/sessions$", self.path)
        if match:
            try:
                body = self._body()
                result = self.product.create_session(
                    user["id"], match.group(1), str(body.get("title") or ""))
                self.product.audit(user["id"], user["username"], "session.create",
                                   "session:" + result["id"])
                return self._send(201, result)
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})

        match = re.match(r"^/api/sessions/([0-9a-f-]+)/turns$", self.path)
        if match:
            try:
                body = self._body()
                session = self.product.get_session(user["id"], match.group(1))
                if not session:
                    return self._send(404, {"error": "session not found"})
                agent = self._agent(user, session["agent_id"])
                text_input = str(body.get("input") or body.get("text") or "")
                if not text_input.strip() or len(text_input.encode()) > 4096:
                    return self._send(400, {"error": "input required (<=4096 bytes)"})
                if not self.product.check_quota(
                        user["id"], "turns_per_session", session_id=session["id"]):
                    return self._send(429, {"error": "turn quota exceeded"})
                turn = self.product.create_turn(user["id"], session["id"], text_input)
                try:
                    job_id = self._enqueue_turn(user, agent, session, turn["id"])
                except ProductError as exc:
                    self.product.finish_turn(turn["id"], "FAILED", error=str(exc)[:500])
                    raise
                return self._send(201, {"id": turn["id"], "job_id": job_id,
                                        "seq": turn["seq"]})
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})

        match = re.match(r"^/api/sessions/([0-9a-f-]+)/files$", self.path)
        if match:
            try:
                session = self.product.get_session(user["id"], match.group(1))
                if not session:
                    return self._send(404, {"error": "session not found"})
                body = self._body()
                name = str(body.get("name") or "")
                if not self.SAFE_FILE.match(name) or ".." in name:
                    return self._send(400, {"error": "invalid file name"})
                import base64 as _b64
                try:
                    raw = _b64.b64decode(str(body.get("content_b64") or ""), validate=True)
                except Exception:
                    return self._send(400, {"error": "invalid file content"})
                if len(raw) > self.MAX_WORKSPACE_FILE:
                    return self._send(400, {"error": "file exceeds %d bytes"
                                            % self.MAX_WORKSPACE_FILE})
                existing = self.product.file(user["id"], session["id"], name)
                if existing is None and not self.product.check_quota(
                        user["id"], "files_per_session", session_id=session["id"]):
                    return self._send(429, {"error": "file quota exceeded"})
                increment = len(raw) - (existing["bytes"] if existing else 0)
                if increment > 0 and not self.product.check_quota(
                        user["id"], "session_bytes", increment=increment,
                        session_id=session["id"]):
                    return self._send(429, {"error": "workspace quota exceeded"})
                meta = self.product.commit_file(user["id"], session["id"], name,
                                                raw, artifact=False)
                self._write_workspace(user["id"], session["agent_id"],
                                      session["id"], name, raw)
                self._write_workspace(user["id"], session["agent_id"],
                                      session["id"], name, raw,
                                      version=meta["version"])
                return self._send(200, meta)
            except ProductError as exc:
                return self._send(400, {"error": str(exc)})
            except Exception:
                return self._send(400, {"error": "invalid file content"})

        match = re.match(r"^/api/turns/([0-9a-f-]+)/cancel$", self.path)
        if match:
            turn = self.product.get_turn(match.group(1))
            if not turn or turn["owner_id"] != user["id"]:
                return self._send(404, {"error": "turn not found"})
            if turn["state"] not in ("QUEUED", "RUNNING", "RECOVERING"):
                return self._send(409, {"error": "turn is already terminal"})
            if turn.get("job_id"):
                try:
                    self.ledger.cancel_job(turn["job_id"], tenant=user["id"])
                except Exception:
                    pass
            if not self.product.finish_turn(turn["id"], "CANCELLED",
                                            error="cancelled by user"):
                return self._send(409, {"error": "turn is already terminal"})
            if turn.get("job_id"):
                self.product.update_execution(turn["job_id"], state="CANCELLED")
            self.product.audit(user["id"], user["username"], "turn.cancel",
                               "turn:" + turn["id"])
            return self._send(200, {"state": "CANCELLED"})

        if self.path == "/api/agents":
            body = self._body()
            name = str(body.get("name") or "").strip()
            kind = str(body.get("runtime_kind") or "").strip()
            if not name or kind not in ("container", "cube", "vm"):
                return self._send(400, {"error": "name and runtime_kind=container|cube|vm are required"})
            if not self.product.check_quota(user["id"], "agents"):
                return self._send(429, {"error": "agent quota exceeded"})
            spec = body.get("spec") or {}
            if not isinstance(spec, dict):
                return self._send(400, {"error": "spec must be an object"})
            vpc_id = body.get("vpc_id")
            if vpc_id:
                vpc = self.vpcs.get(user["id"], str(vpc_id))
                if not vpc or vpc["state"] != "ACTIVE":
                    return self._send(400, {"error": "vpc not found or not active"})
                spec["vpc_id"] = vpc["id"]
            tid = body.get("template_id")
            if tid:
                tpl = self.store.get_template(user["id"], tid)
                if not tpl or tpl["runtime_kind"] != kind:
                    return self._send(400, {"error": "template not found or wrong runtime kind"})
                if kind == "cube":
                    spec["template"] = tpl["ref"]
                else:
                    spec["image"] = tpl["ref"]
            agent_id = self.store.create_agent(user["id"], name, kind, spec)
            return self._send(201, {"id": agent_id})

        match = re.match(r"^/api/agents/([0-9a-f-]+)/tasks$", self.path)
        if match:
            agent = self.store.get_agent(user["id"], match.group(1))
            if not agent:
                return self._send(404, {"error": "agent not found"})
            body = self._body()
            command = str(body.get("command") or "")
            if not command:
                return self._send(400, {"error": "command is required"})
            spec = agent.get("spec") or {}
            if isinstance(spec, str):
                try:
                    spec = json.loads(spec)
                except ValueError:
                    spec = {}
            payload = {"agent_id": agent["id"],
                       "runtime_kind": agent["runtime_kind"],
                       "command": command}
            if spec.get("image"):
                payload["image"] = spec["image"]
            if spec.get("template"):
                payload["template"] = spec["template"]
            if spec.get("vpc_id"):
                payload["vpc_id"] = spec["vpc_id"]
            job_id = self.ledger.enqueue(
                "task", payload,
                idempotency_key=self.headers.get("Idempotency-Key"),
                tenant=user["id"],
            )
            return self._send(201, {"id": job_id})

        match = re.match(r"^/api/vpcs/([0-9a-f-]+)/grants$", self.path)
        if match:
            body = self._body()
            try:
                gid = self.vpcs.create_grant(user["id"], match.group(1),
                                             str(body.get("src_agent_id") or ""),
                                             str(body.get("dst_agent_id") or ""))
            except ValueError as exc:
                return self._send(400, {"error": str(exc)})
            return self._send(201, {"id": gid})

        if self.path == "/api/vpcs":
            body = self._body()
            try:
                vpc = self.vpcs.allocate(user["id"], body.get("name"),
                                         self.headers.get("Idempotency-Key")
                                         or body.get("idempotency_key"))
            except RuntimeError as exc:
                return self._send(409, {"error": str(exc)})
            return self._send(201, vpc)

        if self.path == "/api/templates":
            body = self._body()
            name = str(body.get("name") or "").strip()
            kind = str(body.get("runtime_kind") or "").strip()
            ref = str(body.get("ref") or "").strip()
            if not name or kind not in ("container", "cube", "vm") or not ref:
                return self._send(400, {"error": "name, runtime_kind=container|cube|vm, ref required"})
            return self._send(201, {"id": self.store.create_template(user["id"], name, kind, ref)})

        match = re.match(r"^/api/tasks/([0-9a-f-]+)/(stop|resume)$", self.path)
        if match:
            job = self.ledger.get(match.group(1))
            if not job or job["tenant"] != user["id"]:
                return self._send(404, {"error": "task not found"})
            if job["state"] not in ("RUNNING", "CLAIMED") or not job.get("runtime_ref"):
                return self._send(409, {"error": "task has no active runtime"})
            payload = payload_of(job)
            adapter = get_runtime(job.get("runtime_kind") or payload.get("runtime_kind") or "container", payload)
            try:
                if match.group(2) == "stop":
                    adapter.pause(job["runtime_ref"])
                else:
                    adapter.resume(job["runtime_ref"])
            except Exception as exc:
                return self._send(409, {"error": str(exc)})
            return self._send(200, {match.group(2): True})

        match = re.match(r"^/api/tasks/([0-9a-f-]+)/cancel$", self.path)
        if match:
            job = self.ledger.get(match.group(1))
            if not job or job["tenant"] != user["id"]:
                return self._send(404, {"error": "task not found"})
            ok = self.ledger.cancel_job(match.group(1), tenant=user["id"])
            if not ok:
                return self._send(409, {"error": "task is not cancellable"})
            return self._send(200, {"cancelled": True})
        return self._send(404, {"error": "not found"})

    # --------------------------------------------------------------- DELETE
    def do_DELETE(self):
        principal = self._principal()
        if principal is None:
            return self._send(401, {"error": "unauthorized"})
        if self.path.startswith("/api/objects"):
            return self._objects_delete(principal)
        if self.path.startswith("/api/files"):
            return self._files_delete(principal)
        user = (principal.get("user")
                if principal["kind"] == "user" else None)
        if user is None:
            return self._send(403, {"error": "workload credential cannot use this API"})
        match = re.match(r"^/api/sessions/([0-9a-f-]+)$", self.path)
        if match:
            session = self.product.get_session(user["id"], match.group(1))
            if not session:
                return self._send(404, {"error": "session not found"})
            for turn in self.product.active_turns(user["id"], session["id"]):
                if turn.get("job_id"):
                    try:
                        self.ledger.cancel_job(turn["job_id"], tenant=user["id"])
                    except Exception:
                        pass
                if self.product.finish_turn(turn["id"], "CANCELLED",
                                            error="session closed"):
                    if turn.get("job_id"):
                        self.product.update_execution(turn["job_id"], state="CANCELLED")
            if not self.product.close_session(user["id"], session["id"]):
                return self._send(404, {"error": "session not found or already closed"})
            self.product.audit(user["id"], user["username"], "session.close",
                               "session:" + session["id"])
            return self._send(200, {"state": "CLOSED"})
        match = re.match(r"^/api/sessions/([0-9a-f-]+)/files/([A-Za-z0-9][A-Za-z0-9_.-]{0,63})$", self.path)
        if match:
            session = self.product.get_session(user["id"], match.group(1))
            if not session:
                return self._send(404, {"error": "session not found"})
            if not self.product.delete_file(user["id"], session["id"], match.group(2)):
                return self._send(404, {"error": "file not found"})
            try:
                self.files.delete(user["id"], self._workspace_path(
                    session["agent_id"], session["id"], match.group(2)))
            except Exception:
                pass
            return self._send(200, {"deleted": True})
        match = re.match(r"^/api/vpcs/([0-9a-f-]+)/grants/([0-9a-f-]+)$", self.path)
        if match:
            if not self.vpcs.delete_grant(user["id"], match.group(1), match.group(2)):
                return self._send(404, {"error": "grant not found"})
            return self._send(200, {"deleted": True})
        match = re.match(r"^/api/vpcs/([0-9a-f-]+)$", self.path)
        if match:
            if not self.vpcs.release(user["id"], match.group(1)):
                return self._send(404, {"error": "vpc not found"})
            return self._send(202, {"release_requested": True,
                                    "message": "VLAN remains reserved until network cleanup completes"})
        match = re.match(r"^/api/templates/([0-9a-f-]+)$", self.path)
        if match:
            if not self.store.delete_template(user["id"], match.group(1)):
                return self._send(404, {"error": "template not found"})
            return self._send(200, {"deleted": True})
        match = re.match(r"^/api/agents/([0-9a-f-]+)$", self.path)
        if match:
            if not self.store.delete_agent(user["id"], match.group(1)):
                return self._send(404, {"error": "agent not found"})
            return self._send(200, {"deleted": True})
        return self._send(404, {"error": "not found"})


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    ledger = Ledger(config.DB_DSN)
    ledger.init_schema()
    store = PlatformStore(ledger)
    store.init()
    if config.ADMIN_TOKEN:
        store.seed_user(config.ADMIN_USER, config.ADMIN_TOKEN)
    Handler.ledger = ledger
    Handler.store = store
    Handler.s3 = S3()
    Handler.files = FileWorkspace()
    Handler.vpcs = VpcLedger(ledger)
    Handler.vpcs.init()
    Handler.product = ProductStore(ledger)
    Handler.product.init()
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    log.info("api listening on :8080")
    server.serve_forever()


if __name__ == "__main__":
    main()
