"""Resident code tool runtime for v57 Tool Sessions.

The Pod is intentionally not labelled ``agentone.io/managed``: it is owned by
the Tool Session registry, not by the one-shot ledger release loop.  The API
starts/probes it; closing or expiring the Tool Session deletes it.

Protocol (v57.1):
  GET  /health                    -> {status, capabilities}
  POST /execute                   -> {state, exit_code, stdout, stderr, files}
  POST /cancel                    -> queued invocation cancellation
  GET  /files?prefix=             -> {items: [manifest]}
  GET  /files?path=...            -> raw bytes
  PUT  /files?path=...            -> manifest

All routes except ``/health`` require ``Authorization: Bearer <token>``.
"""
import base64
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from kubernetes import client, config as k8s_config

from . import config

SERVER = r'''
import contextlib, hashlib, io, json, mimetypes, os, posixpath, re, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

WORKDIR = os.path.realpath(
    os.environ.get("AGENTONE_TOOL_WORKDIR", "/tmp/agentone-workspace"))
MAX_FILE = int(os.environ.get("AGENTONE_TOOL_MAX_FILE_BYTES", str(8 * 1024 * 1024)))
MAX_FILES = int(os.environ.get("AGENTONE_TOOL_MAX_FILES", "128"))
MAX_TOTAL = int(os.environ.get("AGENTONE_TOOL_MAX_TOTAL_BYTES",
                               str(64 * 1024 * 1024)))
MAX_OUTPUT = int(os.environ.get("AGENTONE_CODE_OUTPUT_MAX_BYTES", "65536"))
FENCE = int(os.environ.get("AGENTONE_TOOL_FENCE", "0") or 0)
os.makedirs(WORKDIR, exist_ok=True)
NS = {}
LOCK = threading.RLock()
RESULTS = {}
INFLIGHT = set()
CANCELLED = set()
TOKEN = os.environ.get("AGENTONE_TOOL_TOKEN", "")
_SECRET, _, _EXP = TOKEN.partition(".")
try:
    _EXP = int(_EXP) if _EXP else 0
except ValueError:
    _EXP = 0


class BadPath(Exception):
    pass


def _resolve(path):
    path = str(path or "")
    if not path or "\x00" in path or path.startswith("/") or "\\" in path:
        raise BadPath("invalid path")
    norm = posixpath.normpath(path)
    if norm in (".", "..") or norm.startswith("../"):
        raise BadPath("invalid path")
    full = os.path.realpath(os.path.join(WORKDIR, norm))
    if not (full == WORKDIR or full.startswith(WORKDIR + os.sep)):
        raise BadPath("invalid path")
    return norm, full


def _manifest(norm, full):
    st = os.stat(full)
    h = hashlib.sha256()
    with open(full, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return {"path": norm, "size": st.st_size, "sha256": h.hexdigest(),
            "mime": mimetypes.guess_type(norm)[0] or "application/octet-stream",
            "mtime": int(st.st_mtime)}


def _usage():
    count = 0
    total = 0
    for root, _dirs, files in os.walk(WORKDIR):
        for name in files:
            full = os.path.join(root, name)
            if os.path.islink(full):
                continue
            count += 1
            try:
                total += os.stat(full).st_size
            except OSError:
                pass
    return count, total


def _quota_ok(extra=0, extra_files=0):
    count, total = _usage()
    return (count + extra_files <= MAX_FILES and
            total + extra <= MAX_TOTAL)


def _collect(paths):
    out = []
    if paths is True:
        for root, _dirs, files in os.walk(WORKDIR):
            for name in files:
                full = os.path.join(root, name)
                if os.path.islink(full):
                    continue
                if len(out) >= MAX_FILES:
                    return out
                out.append(_manifest(os.path.relpath(full, WORKDIR), full))
        return out
    for p in list(paths or [])[:MAX_FILES]:
        try:
            norm, full = _resolve(p)
        except BadPath:
            continue
        if os.path.isfile(full):
            out.append(_manifest(norm, full))
    return out


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(self, code, raw, headers=None):
        self.send_response(code)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _denied(self):
        if TOKEN:
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                return (401, {"error": "unauthorized"})
            if _EXP and time.time() > _EXP:
                return (401, {"error": "token expired",
                              "code": "TOKEN_EXPIRED"})
        if FENCE:
            try:
                fence = int(self.headers.get("X-AgentOne-Fence") or 0)
            except ValueError:
                fence = 0
            if fence < FENCE:
                return (409, {"error": "stale lease",
                              "code": "TOOL_LEASE_STALE"})
        return None

    def _query(self):
        return parse_qs(urlsplit(self.path).query)

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok",
                                    "capabilities": ["execute", "files", "cancel"]})
        denied = self._denied()
        if denied:
            return self._send(*denied)
        parts = urlsplit(self.path)
        if parts.path == "/files":
            q = parse_qs(parts.query)
            path = (q.get("path") or [""])[0]
            if path:
                try:
                    norm, full = _resolve(path)
                    if not os.path.isfile(full):
                        return self._send(404, {"error": "not found"})
                    with open(full, "rb") as f:
                        raw = f.read(MAX_FILE + 1)
                except BadPath:
                    return self._send(400, {"error": "invalid path",
                                            "code": "TOOL_FILE_PATH_INVALID"})
                if len(raw) > MAX_FILE:
                    return self._send(413, {"error": "file too large",
                                            "code": "TOOL_FILE_TOO_LARGE"})
                return self._send_bytes(200, raw, {
                    "Content-Type": mimetypes.guess_type(norm)[0]
                    or "application/octet-stream",
                    "X-Content-SHA256": hashlib.sha256(raw).hexdigest()})
            prefix = (q.get("prefix") or [""])[0]
            items = []
            try:
                base = _resolve(prefix or ".")[0]
            except BadPath:
                if prefix:
                    return self._send(400, {"error": "invalid path"})
                base = "."
            for root, _dirs, files in os.walk(
                    WORKDIR if base == "." else os.path.join(WORKDIR, base)):
                for name in files:
                    full = os.path.join(root, name)
                    if os.path.islink(full):
                        continue
                    if len(items) >= MAX_FILES:
                        break
                    items.append(_manifest(os.path.relpath(full, WORKDIR), full))
            return self._send(200, {"items": items})
        return self._send(404, {"error": "not found"})

    def do_PUT(self):
        denied = self._denied()
        if denied:
            return self._send(*denied)
        parts = urlsplit(self.path)
        if parts.path != "/files":
            return self._send(404, {"error": "not found"})
        path = (parse_qs(parts.query).get("path") or [""])[0]
        try:
            norm, full = _resolve(path)
        except BadPath:
            return self._send(400, {"error": "invalid path",
                                    "code": "TOOL_FILE_PATH_INVALID"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_FILE:
            return self._send(413, {"error": "file too large",
                                    "code": "TOOL_FILE_TOO_LARGE"})
        raw = self.rfile.read(n) if n else b""
        expected = self.headers.get("X-Content-SHA256")
        if expected and hashlib.sha256(raw).hexdigest() != expected:
            return self._send(400, {"error": "checksum mismatch",
                                    "code": "TOOL_FILE_CHECKSUM_MISMATCH"})
        with LOCK:
            if not os.path.isfile(full) and not _quota_ok(len(raw), 1):
                return self._send(413, {"error": "workspace quota exceeded",
                                        "code": "TOOL_WORKSPACE_QUOTA"})
            if os.path.isfile(full) and not _quota_ok(
                    max(0, len(raw) - os.stat(full).st_size), 0):
                return self._send(413, {"error": "workspace quota exceeded",
                                        "code": "TOOL_WORKSPACE_QUOTA"})
            os.makedirs(os.path.dirname(full), exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".upload-",
                                       dir=os.path.dirname(full))
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(raw)
                os.replace(tmp, full)
            finally:
                if os.path.exists(tmp):
                    try:
                        os.unlink(tmp)
                    except OSError:
                        pass
        return self._send(200, {"file": _manifest(norm, full)})

    def do_POST(self):
        denied = self._denied()
        if denied:
            return self._send(*denied)
        if self.path == "/cancel":
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                return self._send(400, {"error": "invalid json"})
            key = str(body.get("invocation_key") or "")
            if not key:
                return self._send(400, {"error": "invocation_key required"})
            if key in RESULTS:
                return self._send(200, {"state": "already_finished",
                                        "result": RESULTS[key]})
            CANCELLED.add(key)
            return self._send(200, {"state": "cancel_requested"})
        if self.path != "/execute":
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "invalid json"})
        key = str(body.get("invocation_key") or "")
        if key and key in RESULTS:
            return self._send(200, RESULTS[key])
        code = str(body.get("code") or "")
        outputs = (body.get("files") or {}).get("outputs")
        out, err = io.StringIO(), io.StringIO()
        state, exit_code = "SUCCEEDED", 0
        with LOCK:
            if key and key in RESULTS:
                return self._send(200, RESULTS[key])
            if key and key in CANCELLED:
                CANCELLED.discard(key)
                result = {"state": "CANCELLED", "exit_code": 130,
                          "stdout": "", "stderr": "cancelled before start"}
                RESULTS[key] = result
                return self._send(200, result)
            if key:
                if key in INFLIGHT:
                    return self._send(409, {
                        "error": "invocation in progress",
                        "code": "TOOL_INVOCATION_CONFLICT"})
                INFLIGHT.add(key)
            try:
                os.chdir(WORKDIR)
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    exec(compile(code, "<tool>", "exec"), NS)
            except BaseException as exc:
                state, exit_code = "FAILED", 1
                err.write(type(exc).__name__ + ": " + str(exc))
            files = {}
            if outputs not in (None, False):
                try:
                    files = {"outputs": _collect(outputs)}
                except Exception as exc:
                    state = "PARTIAL" if state == "SUCCEEDED" else state
                    err.write("output collection failed: %s" % exc)
            result = {"state": state, "exit_code": exit_code,
                      "stdout": out.getvalue()[:MAX_OUTPUT],
                      "stderr": err.getvalue()[:MAX_OUTPUT], "files": files}
            if key:
                INFLIGHT.discard(key)
                RESULTS[key] = result
        return self._send(200, result)


ThreadingHTTPServer(("0.0.0.0", 8099), H).serve_forever()
'''

READY_TIMEOUT = 45


def _client():
    k8s_config.load_incluster_config()
    return client.CoreV1Api()


def _name(session_id):
    return "agentone-tool-" + session_id.replace("-", "")[:20]


def _pod_token(pod):
    try:
        for item in pod.spec.containers[0].env or []:
            if item.name == "AGENTONE_TOOL_TOKEN":
                return item.value
    except Exception:
        pass
    return None


def _start_with_server(session_id, server_code, image, *, env_extra=None,
                       memory_limit="512Mi", memory_request="64Mi",
                       cpu_limit="1", cpu_request="100m",
                       extra_volumes=None, namespace=None, fence=0):
    namespace = namespace or config.RUNTIME_NAMESPACE
    core = _client()
    name = _name(session_id)
    token = secrets.token_urlsafe(24)
    ttl = int(config.TOOL_TOKEN_TTL_SECONDS or 0)
    if ttl > 0:
        token = "%s.%d" % (token, int(time.time()) + ttl)
    command = "exec python3 -c " + json.dumps(
        "import base64;exec(base64.b64decode(%r))" %
        base64.b64encode(server_code.encode()).decode())
    env = [client.V1EnvVar(name="AGENTONE_TOOL_TOKEN", value=token),
           client.V1EnvVar(name="AGENTONE_TOOL_FENCE", value=str(int(fence or 0)))]
    for key, value in (env_extra or {}).items():
        env.append(client.V1EnvVar(name=key, value=value))
    mounts = [client.V1VolumeMount(name="tmp", mount_path="/tmp")]
    volumes = [client.V1Volume(
        name="tmp", empty_dir=client.V1EmptyDirVolumeSource())]
    for vol_name, mount_path in extra_volumes or []:
        volumes.append(client.V1Volume(
            name=vol_name,
            empty_dir=client.V1EmptyDirVolumeSource(
                size_limit="256Mi")))
        mounts.append(client.V1VolumeMount(name=vol_name,
                                          mount_path=mount_path))
    body = client.V1Pod(
        metadata=client.V1ObjectMeta(
            name=name,
            labels={"agentone.io/tool-session": session_id},
            annotations={"agentone.io/tool-session": session_id}),
        spec=client.V1PodSpec(
            restart_policy="Never",
            automount_service_account_token=False,
            enable_service_links=False,
            active_deadline_seconds=None,
            containers=[client.V1Container(
                name="tool",
                image=image,
                image_pull_policy="Never",
                command=["sh", "-c", command],
                env=env,
                ports=[client.V1ContainerPort(container_port=8099)],
                volume_mounts=mounts,
                resources=client.V1ResourceRequirements(
                    requests={"cpu": cpu_request, "memory": memory_request},
                    limits={"cpu": cpu_limit, "memory": memory_limit}),
                security_context=client.V1SecurityContext(
                    run_as_non_root=True, run_as_user=65534,
                    run_as_group=65534, allow_privilege_escalation=False,
                    read_only_root_filesystem=True,
                    capabilities=client.V1Capabilities(drop=["ALL"]),
                    seccomp_profile=client.V1SeccompProfile(
                        type="RuntimeDefault")))],
            volumes=volumes))
    for attempt in (1, 2):
        try:
            core.create_namespaced_pod(namespace, body)
            break
        except Exception as exc:
            if getattr(exc, "status", None) != 409:
                raise
            pod = core.read_namespaced_pod(name, namespace)
            if (pod.metadata.labels or {}).get("agentone.io/tool-session") != session_id:
                raise RuntimeError("tool session pod name collision")
            if getattr(pod.metadata, "deletion_timestamp", None):
                # A terminating Pod still holds the name (and its old token).
                # Wait for removal before recreating; adopting its token would
                # hand the caller a credential that dies with the old Pod.
                deadline = time.time() + 30
                while time.time() < deadline:
                    time.sleep(0.5)
                    try:
                        core.read_namespaced_pod(name, namespace)
                    except Exception as read_exc:
                        if getattr(read_exc, "status", None) == 404:
                            break
                else:
                    raise RuntimeError("tool session pod is still terminating")
                if attempt == 2:
                    raise
                continue
            # The existing Pod keeps its own token; adopting the newly
            # generated token would make every later execute fail with 401.
            token = _pod_token(pod) or token
            break
    deadline = time.time() + READY_TIMEOUT
    address = None
    while time.time() < deadline:
        pod = core.read_namespaced_pod(name, namespace)
        address = pod.status.pod_ip
        if address and pod.status.phase == "Running":
            try:
                with urllib.request.urlopen(
                        "http://%s:8099/health" % address, timeout=2) as resp:
                    if resp.status == 200:
                        return {"ref": name, "address": address,
                                "token": token}
            except Exception:
                pass
        time.sleep(1)
    raise RuntimeError("tool session runtime did not become ready")


def start(session_id, image=None, namespace=None, fence=0, *,
          memory_limit="512Mi", memory_request="64Mi",
          cpu_limit="1", cpu_request="100m", max_file_bytes=None,
          max_files=None, max_total_bytes=None, max_output_bytes=None):
    env = {
        "AGENTONE_TOOL_MAX_FILE_BYTES": str(int(max_file_bytes or config.CODE_TOOL_MAX_FILE_BYTES)),
        "AGENTONE_TOOL_MAX_FILES": str(int(max_files or 128)),
        "AGENTONE_TOOL_MAX_TOTAL_BYTES": str(int(max_total_bytes or 64 * 1024 * 1024)),
        "AGENTONE_CODE_OUTPUT_MAX_BYTES": str(int(max_output_bytes or config.CODE_OUTPUT_MAX_BYTES)),
    }
    return _start_with_server(
        session_id, SERVER, image or config.CODE_TOOL_IMAGE, env_extra=env,
        memory_limit=memory_limit, memory_request=memory_request,
        cpu_limit=cpu_limit, cpu_request=cpu_request,
        namespace=namespace, fence=fence)


def stop(ref, namespace=None):
    if not ref:
        return
    namespace = namespace or config.RUNTIME_NAMESPACE
    try:
        _client().delete_namespaced_pod(ref, namespace,
                                        grace_period_seconds=0)
    except Exception as exc:
        if getattr(exc, "status", None) != 404:
            raise


def _request(address, path, method="GET", data=None, headers=None,
             timeout=60):
    request = urllib.request.Request(
        "http://%s:8099%s" % (address, path), data=data, method=method,
        headers=headers or {})
    attempts = 3 if method in ("POST", "PUT") else 1
    for attempt in range(attempts):
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, ConnectionError):
            # A freshly scheduled Pod occasionally refuses the first
            # connection across nodes.  POST/PUT are idempotent here: execute
            # is deduplicated by invocation_key and uploads overwrite.
            if attempt + 1 >= attempts:
                raise
            time.sleep(0.5 * (attempt + 1))


def execute(address, code, timeout=60, token=None, invocation_key=None,
            files=None, fence=None):
    payload = {"code": code, "invocation_key": invocation_key}
    if files is not None:
        payload["files"] = files
    body = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if fence is not None:
        headers["X-AgentOne-Fence"] = str(int(fence))
    with _request(address, "/execute", "POST", body, headers, timeout) as r:
        return json.loads(r.read() or b"{}")


def cancel(address, invocation_key, token=None, timeout=10, fence=None):
    body = json.dumps({"invocation_key": invocation_key}).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if fence is not None:
        headers["X-AgentOne-Fence"] = str(int(fence))
    try:
        with _request(address, "/cancel", "POST", body, headers, timeout) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return {"http": exc.code, "error": exc.read().decode()[:200]}


def put_file(address, path, data, token=None, timeout=60, fence=None):
    headers = {"Content-Type": "application/octet-stream"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if fence is not None:
        headers["X-AgentOne-Fence"] = str(int(fence))
    query = urllib.parse.urlencode({"path": path})
    with _request(address, "/files?" + query, "PUT", data, headers,
                  timeout) as r:
        return json.loads(r.read() or b"{}")


def get_file(address, path, token=None, timeout=60, fence=None):
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    if fence is not None:
        headers["X-AgentOne-Fence"] = str(int(fence))
    query = urllib.parse.urlencode({"path": path})
    with _request(address, "/files?" + query, "GET", headers=headers,
                  timeout=timeout) as r:
        return r.read()


def list_files(address, prefix="", token=None, timeout=30, fence=None):
    headers = {}
    if token:
        headers["Authorization"] = "Bearer " + token
    if fence is not None:
        headers["X-AgentOne-Fence"] = str(int(fence))
    query = urllib.parse.urlencode({"prefix": prefix})
    with _request(address, "/files?" + query, headers=headers,
                  timeout=timeout) as r:
        return json.loads(r.read() or b"{}")


def reconcile(ledger):
    """Delete runtimes for closed/expired sessions; clear missing addresses."""
    from .capabilities import CapabilityStore
    store = CapabilityStore(ledger)
    rows = {item["id"]: item for item in store.tool_session_runtimes()}
    core = _client()
    namespace = config.RUNTIME_NAMESPACE
    pods = core.list_namespaced_pod(
        namespace, label_selector="agentone.io/tool-session").items
    live = set()
    for pod in pods:
        label = (pod.metadata.labels or {}).get("agentone.io/tool-session")
        if not label:
            continue
        live.add(label)
        item = rows.get(label)
        age = time.time() - pod.metadata.creation_timestamp.timestamp()
        if item and item["state"] in ("ACTIVE", "IDLE"):
            continue
        if item is None and age < 120:
            continue
        try:
            core.delete_namespaced_pod(pod.metadata.name, namespace)
        except Exception as exc:
            if getattr(exc, "status", None) != 404:
                raise
    for sid, item in rows.items():
        if item["state"] in ("ACTIVE", "IDLE") and sid not in live:
            store.clear_tool_session_runtime(sid)
        elif item["state"] == "CLOSING" and sid not in live:
            store.finalize_tool_session_close(sid)
