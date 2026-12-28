#!/usr/bin/env python3
"""Read-only AgentOne cluster operations MCP server (Streamable HTTP, JSON-RPC).

Deployed inside agentone-system with a read-only ServiceAccount. Exposes only
five read-only tools used by the cluster-ops agent. Never exposes Secrets,
kubeconfigs, tokens, or write operations.
"""
import hmac
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
SA_TOKEN = open(SA_DIR + "/token", encoding="utf-8").read().strip()
SA_CA = SA_DIR + "/ca.crt"
API = "https://kubernetes.default.svc"
AUTH_TOKEN = os.environ.get("OPS_MCP_TOKEN", "").strip()
PROTOCOL_VERSION = "2024-11-05"
MAX_BODY = 1024 * 1024
MAX_TOOL_TEXT = 36000
ALLOWED_NAMESPACE = re.compile(r"^agentone-[a-z0-9-]{1,40}$")
SSL_CTX = ssl.create_default_context(cafile=SA_CA)

REDACTIONS = (
    (re.compile(r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s\"',;]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:password|passwd|pwd|token|api[_-]?key|secret|dsn|kubeconfig)\s*[\"']?\s*[:=]\s*[\"']?)[^\s\"',;]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]{12,}"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(postgres(?:ql)?://)[^\s\"']+"), r"\1[REDACTED]"),
)


def redact(text, limit=1200):
    value = str(text or "")
    for pattern, repl in REDACTIONS:
        value = pattern.sub(repl, value)
    if len(value) > limit:
        value = value[:limit - 20] + " ... [truncated]"
    return value


def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _request(path, params=None, timeout=12, raw=False):
    url = API + path
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    req = urllib.request.Request(url, headers={
        "Authorization": "Bearer " + SA_TOKEN,
        "Accept": "application/json" if not raw else "*/*",
    })
    try:
        with urllib.request.urlopen(req, context=SSL_CTX, timeout=timeout) as resp:
            body = resp.read(4 * 1024 * 1024)
            if raw:
                return resp.status, body.decode("utf-8", "replace")
            return resp.status, json.loads(body or b"{}")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(600).decode("utf-8", "replace")
        except Exception:
            pass
        raise RuntimeError("kubernetes API %s %s -> HTTP %s %s" % (
            "GET", path, exc.code, redact(detail, 300))) from None


def kget(path, params=None, timeout=12):
    return _request(path, params=params, timeout=timeout, raw=False)[1]


def _check_namespace(ns):
    value = str(ns or "agentone-system").strip()
    if not ALLOWED_NAMESPACE.match(value):
        raise ValueError("namespace must be an agentone-* namespace")
    return value


def _ready_condition(item):
    for cond in (item.get("status") or {}).get("conditions") or []:
        if cond.get("type") == "Ready":
            return cond.get("status")
    return None


def get_cluster_summary(args):
    nodes = kget("/api/v1/nodes").get("items") or []
    node_rows = []
    for node in nodes:
        meta = node.get("metadata") or {}
        status = node.get("status") or {}
        addresses = {a.get("type"): a.get("address") for a in status.get("addresses") or []}
        roles = sorted(k.split("/", 1)[1] for k in (meta.get("labels") or {}) if k.startswith("node-role.kubernetes.io/"))
        node_rows.append({
            "name": meta.get("name"),
            "ready": _ready_condition(node),
            "roles": roles,
            "internal_ip": addresses.get("InternalIP"),
            "kubelet": (status.get("nodeInfo") or {}).get("kubeletVersion"),
            "gpu_allocatable": (status.get("allocatable") or {}).get("nvidia.com/gpu"),
            "unschedulable": bool((node.get("spec") or {}).get("unschedulable")),
        })
    deployments = []
    namespaces = ("agentone-system", "agentone-data", "agentone-ai", "agentone-pool",
                  "agentone-runtime", "agentone-vm", "agentone-registry")
    for ns in namespaces:
        try:
            items = kget("/apis/apps/v1/namespaces/%s/deployments" % ns).get("items") or []
        except RuntimeError:
            continue
        for d in items:
            spec = d.get("spec") or {}
            st = d.get("status") or {}
            deployments.append({
                "namespace": ns,
                "name": (d.get("metadata") or {}).get("name"),
                "desired": spec.get("replicas", 0),
                "ready": st.get("readyReplicas", 0),
                "available": st.get("availableReplicas", 0),
            })
    pvcs = []
    for ns in ("agentone-system", "agentone-data", "agentone-ai", "agentone-registry"):
        try:
            items = kget("/api/v1/namespaces/%s/persistentvolumeclaims" % ns).get("items") or []
        except RuntimeError:
            continue
        for p in items:
            spec = p.get("spec") or {}
            st = p.get("status") or {}
            pvcs.append({
                "namespace": ns,
                "name": (p.get("metadata") or {}).get("name"),
                "phase": st.get("phase"),
                "storage_class": spec.get("storageClassName"),
                "access_modes": spec.get("accessModes"),
                "capacity": (st.get("capacity") or {}).get("storage"),
            })
    return {
        "collected_at": now_utc(),
        "source": "kubernetes read-only API",
        "nodes": node_rows,
        "agentone_deployments": deployments,
        "agentone_pvcs": pvcs,
        "notes": "Read-only summary; secrets/configmaps are not read. Node-level CephFS mount type requires host-level findmnt and is not asserted here.",
    }


def _http_probe(url, timeout=5):
    try:
        req = urllib.request.Request(url, headers={"Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read(400).decode("utf-8", "replace")
            return {"url": url, "status": resp.status, "body": redact(body, 200)}
    except urllib.error.HTTPError as exc:
        return {"url": url, "status": exc.code, "body": redact(exc.read(300).decode("utf-8", "replace"), 200)}
    except Exception as exc:
        return {"url": url, "status": None, "error": type(exc).__name__}


def _recent_events(ns, since_minutes=30, limit=15):
    items = kget("/api/v1/namespaces/%s/events" % ns).get("items") or []
    now = datetime.now(timezone.utc)
    out = []
    for ev in items:
        last = ev.get("lastTimestamp") or ev.get("eventTime") or ev.get("firstTimestamp")
        if isinstance(last, str):
            try:
                dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
            except ValueError:
                dt = None
        else:
            dt = None
        if dt is not None and (now - dt).total_seconds() > since_minutes * 60:
            continue
        if ev.get("type") != "Warning":
            continue
        obj = ev.get("involvedObject") or {}
        out.append({
            "last_time": last,
            "reason": ev.get("reason"),
            "count": ev.get("count", 1),
            "object": "%s/%s" % (obj.get("kind"), obj.get("name")),
            "message": redact(ev.get("message") or "", 500),
        })
    out.sort(key=lambda x: str(x.get("last_time") or ""), reverse=True)
    return out[:limit]


def get_agentone_health(args):
    env = str((args or {}).get("environment") or "both").lower()
    if env not in ("production", "preview", "both"):
        raise ValueError("environment must be production, preview or both")
    since = max(1, min(180, int((args or {}).get("since_minutes") or 30)))
    ns = "agentone-system"
    deployments = kget("/apis/apps/v1/namespaces/%s/deployments" % ns).get("items") or []
    pods = kget("/api/v1/namespaces/%s/pods" % ns).get("items") or []
    prod_names = {"agentone-api", "agentone-worker", "agentone-reconciler",
                  "agentone-egress-proxy", "agentone-network-controller"}
    def selected(name, prefix):
        if env == "production":
            return name in prod_names
        if env == "preview":
            return name.startswith("agentone-preview-")
        return name in prod_names or name.startswith("agentone-preview-")
    dep_rows = []
    for d in deployments:
        meta = d.get("metadata") or {}
        name = meta.get("name") or ""
        if not selected(name, "agentone-preview-"):
            continue
        spec = d.get("spec") or {}
        st = d.get("status") or {}
        dep_rows.append({"name": name, "desired": spec.get("replicas", 0),
                         "ready": st.get("readyReplicas", 0),
                         "updated": st.get("updatedReplicas", 0)})
    pod_rows = []
    for p in pods:
        meta = p.get("metadata") or {}
        name = meta.get("name") or ""
        if not selected(name, "agentone-preview-"):
            continue
        status = p.get("status") or {}
        cs = status.get("containerStatuses") or []
        pod_rows.append({
            "name": name,
            "phase": status.get("phase"),
            "node": (p.get("spec") or {}).get("nodeName"),
            "ready": all(c.get("ready") for c in cs) if cs else False,
            "restarts": sum(int(c.get("restartCount") or 0) for c in cs),
        })
    probes = []
    if env in ("production", "both"):
        probes.append(_http_probe("http://agentone-api.agentone-system.svc.cluster.local/health"))
        probes.append(_http_probe("http://agentone-api.agentone-system.svc.cluster.local/ready"))
    if env in ("preview", "both"):
        probes.append(_http_probe("http://agentone-preview-api.agentone-system.svc.cluster.local/ready"))
    ai_pods = []
    try:
        for p in kget("/api/v1/namespaces/agentone-ai/pods").get("items") or []:
            meta = p.get("metadata") or {}
            name = meta.get("name") or ""
            if any(k in name for k in ("agentone-vllm", "agentone-embedder", "agentone-qdrant")):
                st = p.get("status") or {}
                cs = st.get("containerStatuses") or []
                ai_pods.append({"name": name, "phase": st.get("phase"),
                                "node": (p.get("spec") or {}).get("nodeName"),
                                "ready": all(c.get("ready") for c in cs) if cs else False})
    except RuntimeError:
        ai_pods = []
    return {
        "collected_at": now_utc(),
        "environment": env,
        "namespace": ns,
        "deployments": dep_rows,
        "pods": pod_rows,
        "probes": probes,
        "ai_dependency_pods": ai_pods,
        "recent_warning_events": _recent_events(ns, since, 15),
        "source": "kubernetes read-only API + internal /health,/ready probes",
    }


def get_events(args):
    ns = _check_namespace((args or {}).get("namespace"))
    since = max(1, min(1440, int((args or {}).get("since_minutes") or 30)))
    severity = str((args or {}).get("severity") or "Warning").lower()
    if severity not in ("warning", "normal", "all"):
        raise ValueError("severity must be Warning, Normal or All")
    items = kget("/api/v1/namespaces/%s/events" % ns).get("items") or []
    now = datetime.now(timezone.utc)
    out = []
    for ev in items:
        if severity != "all" and str(ev.get("type") or "").lower() != severity:
            continue
        last = ev.get("lastTimestamp") or ev.get("eventTime") or ev.get("firstTimestamp")
        dt = None
        if isinstance(last, str):
            try:
                dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
            except ValueError:
                dt = None
        if dt is not None and (now - dt).total_seconds() > since * 60:
            continue
        obj = ev.get("involvedObject") or {}
        out.append({
            "type": ev.get("type"),
            "reason": ev.get("reason"),
            "count": ev.get("count", 1),
            "last_time": last,
            "namespace": ns,
            "object": "%s/%s" % (obj.get("kind"), obj.get("name")),
            "message": redact(ev.get("message") or "", 600),
        })
    out.sort(key=lambda x: str(x.get("last_time") or ""), reverse=True)
    return {"collected_at": now_utc(), "namespace": ns, "since_minutes": since,
            "severity": severity, "total": len(out), "items": out[:40]}


def get_pod_logs(args):
    ns = _check_namespace((args or {}).get("namespace"))
    deployment = str((args or {}).get("deployment") or "").strip()
    pod = str((args or {}).get("pod") or "").strip()
    container = str((args or {}).get("container") or "").strip()
    tail = max(10, min(300, int((args or {}).get("tail") or 80)))
    if not deployment and not pod:
        raise ValueError("provide deployment or pod")

    def resolve_deployment(dep_name):
        dep = kget("/apis/apps/v1/namespaces/%s/deployments/%s" % (ns, dep_name))
        selector = ((dep.get("spec") or {}).get("selector") or {}).get("matchLabels") or {}
        if not selector:
            raise ValueError("deployment has no matchLabels selector")
        label_selector = ",".join("%s=%s" % (k, v) for k, v in sorted(selector.items()))
        pods = kget("/api/v1/namespaces/%s/pods" % ns, {"labelSelector": label_selector}).get("items") or []
        if not pods:
            raise ValueError("no pods found for deployment %s" % dep_name)
        def rank(p):
            st = p.get("status") or {}
            ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                        for c in st.get("conditions") or [])
            ts = (p.get("metadata") or {}).get("creationTimestamp") or ""
            return (1 if ready else 0, ts)
        pods.sort(key=rank, reverse=True)
        return pods[0]

    if pod:
        try:
            chosen = kget("/api/v1/namespaces/%s/pods/%s" % (ns, pod))
        except RuntimeError as exc:
            # Small models sometimes put a Deployment name into pod. Resolve
            # that value as a Deployment as a safe read-only fallback.
            fallback = deployment or pod
            try:
                chosen = resolve_deployment(fallback)
            except (RuntimeError, ValueError):
                raise exc from None
            deployment = fallback
            pod = (chosen.get("metadata") or {}).get("name") or ""
    else:
        chosen = resolve_deployment(deployment)
        pod = (chosen.get("metadata") or {}).get("name") or ""
    if not container:
        cs = (chosen.get("spec") or {}).get("containers") or []
        if cs:
            container = cs[0].get("name") or ""
    params = {"tailLines": tail, "timestamps": "true"}
    if container:
        params["container"] = container
    _status, text = _request("/api/v1/namespaces/%s/pods/%s/log" % (ns, pod),
                             params=params, timeout=20, raw=True)
    lines = [redact(line, 500) for line in text.splitlines()]
    joined = "\n".join(lines)
    truncated = len(joined) > MAX_TOOL_TEXT
    if truncated:
        joined = joined[-MAX_TOOL_TEXT:]
    return {"collected_at": now_utc(), "namespace": ns, "deployment": deployment or None,
            "pod": pod, "container": container or None, "tail_lines": len(lines),
            "truncated": truncated, "log": joined,
            "note": "Read-only log tail; sensitive-looking values are redacted."}


def get_storage_status(args):
    ns = "agentone-system"
    pvcs = []
    for ns_name in ("agentone-system", "agentone-data", "agentone-ai", "agentone-registry"):
        try:
            items = kget("/api/v1/namespaces/%s/persistentvolumeclaims" % ns_name).get("items") or []
        except RuntimeError:
            continue
        for p in items:
            spec = p.get("spec") or {}
            st = p.get("status") or {}
            pvcs.append({"namespace": ns_name, "name": (p.get("metadata") or {}).get("name"),
                         "phase": st.get("phase"), "storage_class": spec.get("storageClassName"),
                         "access_modes": spec.get("accessModes"),
                         "capacity": (st.get("capacity") or {}).get("storage")})
    db_pod = None
    try:
        pod = kget("/api/v1/namespaces/agentone-data/pods/agentone-pg-0")
        db_pod = {"name": "agentone-pg-0", "phase": (pod.get("status") or {}).get("phase"),
                  "node": (pod.get("spec") or {}).get("nodeName")}
    except RuntimeError:
        db_pod = None
    return {
        "collected_at": now_utc(),
        "pvcs": pvcs,
        "database_pod": db_pod,
        "note": "Kubernetes PVC/PV read-only status. CephFS node mount type (/data/agentone-artifacts) and RGW object counts require host/S3 checks and are not queried by this read-only K8s tool.",
    }


TOOLS = [
    {
        "name": "get_cluster_summary",
        "description": "Read-only summary of Kubernetes nodes, AgentOne deployments and PVCs. Does not read Secrets or ConfigMaps.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_agentone_health",
        "description": "Read-only health summary for production/preview AgentOne workloads, internal /health,/ready probes, AI dependency pods and recent Warning events.",
        "inputSchema": {"type": "object", "properties": {
            "environment": {"type": "string", "enum": ["production", "preview", "both"], "description": "Which environment to check; default both"},
            "since_minutes": {"type": "integer", "minimum": 1, "maximum": 180, "description": "Warning event lookback window; default 30"},
        }},
    },
    {
        "name": "get_events",
        "description": "Read-only list of recent Kubernetes events for an agentone-* namespace with redacted messages.",
        "inputSchema": {"type": "object", "properties": {
            "namespace": {"type": "string", "description": "agentone-* namespace; default agentone-system"},
            "since_minutes": {"type": "integer", "minimum": 1, "maximum": 1440, "description": "Lookback; default 30"},
            "severity": {"type": "string", "enum": ["Warning", "Normal", "All"], "description": "Event type filter; default Warning"},
        }},
    },
    {
        "name": "get_pod_logs",
        "description": "Read-only tail of logs for one Deployment or Pod in an agentone-* namespace. For Deployment logs use the deployment parameter (for example deployment='agentone-api'); use pod only for an exact Pod name including its generated suffix. Logs are truncated and sensitive-looking values redacted.",
        "inputSchema": {"type": "object", "properties": {
            "namespace": {"type": "string", "description": "agentone-* namespace; default agentone-system"},
            "deployment": {"type": "string", "description": "Deployment name, for example agentone-api. Prefer this for Deployment logs; the server resolves a Ready Pod automatically. Do not pass a Deployment name as pod."},
            "pod": {"type": "string", "description": "Exact Pod name including its generated suffix, for example agentone-api-7d9f9c8b-xxxxx. Use only when a specific Pod name is known; never pass a Deployment name here."},
            "container": {"type": "string", "description": "Optional container name"},
            "tail": {"type": "integer", "minimum": 10, "maximum": 300, "description": "Tail lines; default 80"},
        }},
    },
    {
        "name": "get_storage_status",
        "description": "Read-only Kubernetes PVC/PV status for AgentOne namespaces and PostgreSQL pod status. Does not run node host commands or S3 operations.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]
HANDLERS = {
    "get_cluster_summary": get_cluster_summary,
    "get_agentone_health": get_agentone_health,
    "get_events": get_events,
    "get_pod_logs": get_pod_logs,
    "get_storage_status": get_storage_status,
}
SESSIONS = set()


def _json_bytes(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


class Handler(BaseHTTPRequestHandler):
    server_version = "ops-mcp/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (now_utc(), fmt % args))

    def _send(self, status, payload=None, headers=None):
        body = b"" if payload is None else _json_bytes(payload)
        self.send_response(status)
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?", 1)[0] == "/healthz":
            return self._send(200, {"status": "ok", "service": "ops-mcp"})
        return self._send(404, {"error": "not found"})

    def _authorized(self):
        if not AUTH_TOKEN:
            return False
        got = self.headers.get("Authorization", "")
        return hmac.compare_digest(got, "Bearer " + AUTH_TOKEN)

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/mcp":
            return self._send(404, {"error": "not found"})
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY:
            return self._send(400, {"error": "invalid body size"})
        try:
            msg = json.loads(self.rfile.read(length))
        except Exception:
            return self._send(200, {"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32700, "message": "parse error"}})
        if isinstance(msg, list):
            msg = msg[-1] if msg else {}
        if not isinstance(msg, dict):
            return self._send(200, {"jsonrpc": "2.0", "id": None,
                                    "error": {"code": -32600, "message": "invalid request"}})
        method = msg.get("method")
        req_id = msg.get("id")
        headers = {}
        if method == "initialize":
            sid = uuid.uuid4().hex
            SESSIONS.add(sid)
            headers["Mcp-Session-Id"] = sid
            body = {"jsonrpc": "2.0", "id": req_id, "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ops-mcp", "version": "1.0.0"}}}
            return self._send(200, body, headers)
        if method == "notifications/initialized":
            if req_id is None:
                return self._send(202)
            return self._send(200, {"jsonrpc": "2.0", "id": req_id, "result": {}})
        session = self.headers.get("Mcp-Session-Id")
        if session and session not in SESSIONS:
            return self._send(404, {"jsonrpc": "2.0", "id": req_id,
                                    "error": {"code": -32001, "message": "session not found"}})
        if method == "tools/list":
            return self._send(200, {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        if method == "tools/call":
            params = msg.get("params") or {}
            name = str(params.get("name") or "")
            args = params.get("arguments") or {}
            if name not in HANDLERS:
                return self._send(200, {"jsonrpc": "2.0", "id": req_id,
                                        "error": {"code": -32602, "message": "unknown tool"}})
            try:
                result = HANDLERS[name](args if isinstance(args, dict) else {})
                text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
                if len(text) > MAX_TOOL_TEXT:
                    text = json.dumps({"truncated": True, "excerpt": text[:MAX_TOOL_TEXT]}, ensure_ascii=False)
                sys.stderr.write("%s tool=%s ok\n" % (now_utc(), name))
                return self._send(200, {"jsonrpc": "2.0", "id": req_id, "result": {
                    "content": [{"type": "text", "text": text}], "isError": False}})
            except Exception as exc:
                message = redact("%s: %s" % (type(exc).__name__, exc), 400)
                sys.stderr.write("%s tool=%s error=%s\n" % (now_utc(), name, message))
                return self._send(200, {"jsonrpc": "2.0", "id": req_id, "result": {
                    "content": [{"type": "text", "text": "ERROR: " + message}], "isError": True}})
        if req_id is None:
            return self._send(202)
        return self._send(200, {"jsonrpc": "2.0", "id": req_id,
                                "error": {"code": -32601, "message": "method not found"}})


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
    sys.stderr.write("%s ops-mcp listening 0.0.0.0:8080\n" % now_utc())
    server.serve_forever()
