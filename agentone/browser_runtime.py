"""Resident Browser Tool Runtime (v57.2).

Runs a persistent Chromium profile inside a Tool Session Pod and serves the
same auth/dedupe/file envelope as the Code runtime.  All Playwright calls run
on one dedicated worker thread because the sync API is thread-affine.

Endpoints (all but /health require Bearer token):
  GET  /health
  POST /browser/action
  GET/PUT /files
"""
import json
import urllib.error
import urllib.parse

from . import tool_runtime

SERVER_BROWSER = r'''
import base64, hashlib, json, mimetypes, os, posixpath, queue, re, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

WORKDIR = os.path.realpath(
    os.environ.get("AGENTONE_TOOL_WORKDIR", "/tmp/agentone-workspace"))
MAX_FILE = int(os.environ.get("AGENTONE_TOOL_MAX_FILE_BYTES", str(8 * 1024 * 1024)))
MAX_FILES = int(os.environ.get("AGENTONE_TOOL_MAX_FILES", "128"))
MAX_TOTAL = int(os.environ.get("AGENTONE_TOOL_MAX_TOTAL_BYTES",
                               str(64 * 1024 * 1024)))
MAX_DOWNLOAD = int(os.environ.get("BROWSER_MAX_DOWNLOAD_BYTES",
                                  str(5 * 1024 * 1024)))
FENCE = int(os.environ.get("AGENTONE_TOOL_FENCE", "0") or 0)
MAX_TEXT = int(os.environ.get("BROWSER_MAX_TEXT_BYTES", "8000"))
TIMEOUT = max(5, min(120, int(os.environ.get("BROWSER_TIMEOUT", "45"))))
VIEWPORT = os.environ.get("BROWSER_VIEWPORT", "1280,720")
ALLOW = [x.strip().lower().lstrip(".") for x in
         os.environ.get("BROWSER_ALLOW", "").split(",") if x.strip()]
DENY_ALL = os.environ.get("BROWSER_DENY_ALL", "").lower() in ("1", "true", "yes")
NO_PROXY = [x.strip().lower() for x in
            os.environ.get("BROWSER_NO_PROXY", "").split(",") if x.strip()]
PROXY = os.environ.get("BROWSER_PROXY", "").strip()
PROFILE = "/tmp/agentone-browser-profile"
DOWNLOADS = os.path.join(WORKDIR, "downloads")
os.makedirs(WORKDIR, exist_ok=True)
os.makedirs(DOWNLOADS, exist_ok=True)
TOKEN = os.environ.get("AGENTONE_TOOL_TOKEN", "")
_SECRET, _, _EXP = TOKEN.partition(".")
try:
    _EXP = int(_EXP) if _EXP else 0
except ValueError:
    _EXP = 0
RESULTS = {}
BLOCKED = {"n": 0}
INFLIGHT = set()
CANCELLED = set()
LOCK = threading.RLock()
JOBS = queue.Queue()
STATE = {"pw": None, "ctx": None, "page": None}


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


def _manifest(norm, full):
    h = hashlib.sha256()
    with open(full, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    st = os.stat(full)
    return {"path": norm, "size": st.st_size, "sha256": h.hexdigest(),
            "mime": mimetypes.guess_type(norm)[0] or "application/octet-stream",
            "mtime": int(st.st_mtime)}


def _host_allowed(host):
    if DENY_ALL:
        return False
    if not ALLOW:
        return True
    host = host.lower().rstrip(".")
    return any(host == item or host.endswith("." + item) for item in ALLOW)


def _bypass(host):
    for item in NO_PROXY:
        if item.startswith("."):
            if host == item[1:] or host.endswith(item):
                return True
        elif host == item:
            return True
    return False


def _worker():
    from playwright.sync_api import sync_playwright
    while True:
        fn, box, done = JOBS.get()
        try:
            box["result"] = fn()
        except BaseException as exc:
            box["error"] = exc
        finally:
            done.set()


threading.Thread(target=_worker, daemon=True).start()


def _on_loop(fn, timeout):
    box, done = {}, threading.Event()
    JOBS.put((fn, box, done))
    if not done.wait(timeout):
        raise TimeoutError("browser worker timed out")
    if "error" in box:
        raise box["error"]
    return box.get("result")


def _page():
    if STATE["page"] is not None:
        return STATE["page"]
    from playwright.sync_api import sync_playwright
    pw = sync_playwright().start()
    args = ["--no-sandbox", "--disable-dev-shm-usage",
            "--disable-gpu", "--no-first-run"]
    width, _, height = VIEWPORT.partition(",")
    kwargs = dict(user_data_dir=PROFILE, headless=True, args=args,
                  viewport={"width": int(width or 1280),
                            "height": int(height or 720)})
    if PROXY:
        bypass = ",".join(
            ("*" + item) if item.startswith(".") else item
            for item in NO_PROXY)
        kw = {"server": PROXY}
        if bypass:
            kw["bypass"] = bypass
        kwargs["proxy"] = kw
    ctx = pw.chromium.launch_persistent_context(**kwargs)

    def _guard(route):
        try:
            target = urlsplit(route.request.url)
        except Exception:
            return route.abort()
        if target.scheme in ("http", "https"):
            if not _host_allowed(target.hostname or ""):
                BLOCKED["n"] += 1
                return route.abort("blockedbyclient")
            return route.continue_()
        if target.scheme in ("data", "blob", "about"):
            return route.continue_()
        BLOCKED["n"] += 1
        return route.abort()

    ctx.route("**/*", _guard)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.set_default_timeout(TIMEOUT * 1000)
    STATE.update(pw=pw, ctx=ctx, page=page)
    return page


def _manifest_outputs(paths):
    out = []
    for path in paths:
        try:
            norm, full = _resolve(path)
        except BadPath:
            continue
        if os.path.isfile(full):
            out.append(_manifest(norm, full))
    return out


def _act(body):
    action = str(body.get("action") or "").lower()
    timeout = max(1, min(120, int(body.get("timeout_seconds") or TIMEOUT)))
    page = _page()
    page.set_default_timeout(timeout * 1000)
    blocked_before = BLOCKED["n"]
    url = str(body.get("url") or "").strip()
    selector = str(body.get("selector") or "")
    text = str(body.get("text") or "")
    files = []
    eval_value = None
    if action in ("open", "navigate"):
        if not url:
            raise ValueError("url required")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("only http/https urls are supported")
        if parts.username or parts.password:
            raise ValueError("url must not contain credentials")
        if not _host_allowed(parts.hostname):
            raise ValueError("target not allowed")
        page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
    elif action == "click":
        page.click(selector, timeout=timeout * 1000)
    elif action == "type":
        page.fill(selector, text, timeout=timeout * 1000)
    elif action == "press":
        page.keyboard.press(text or "Enter")
    elif action == "scroll":
        page.mouse.wheel(int(body.get("x") or 0), int(body.get("y") or 0))
    elif action == "back":
        page.go_back(timeout=timeout * 1000)
    elif action == "forward":
        page.go_forward(timeout=timeout * 1000)
    elif action == "reload":
        page.reload(timeout=timeout * 1000)
    elif action == "screenshot":
        name = "screenshots/%d.png" % int(time.time() * 1000)
        norm, full = _resolve(name)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        page.screenshot(path=full, full_page=bool(body.get("full_page")))
        if not _quota_ok(0, 1):
            os.unlink(full)
            raise ValueError("workspace quota exceeded")
        files.append(norm)
    elif action == "pdf":
        name = "documents/%d.pdf" % int(time.time() * 1000)
        norm, full = _resolve(name)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        page.pdf(path=full)
        if not _quota_ok(0, 1):
            os.unlink(full)
            raise ValueError("workspace quota exceeded")
        files.append(norm)
    elif action == "download":
        with page.expect_download(timeout=timeout * 1000) as info:
            if selector:
                page.click(selector, timeout=timeout * 1000)
            elif url:
                page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
            else:
                raise ValueError("download needs selector or url")
        download = info.value
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", download.suggested_filename or "download")
        norm, full = _resolve("downloads/" + safe)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        download.save_as(full)
        size = os.path.getsize(full)
        if size > MAX_DOWNLOAD:
            os.unlink(full)
            raise ValueError("download exceeds %d bytes" % MAX_DOWNLOAD)
        if not _quota_ok(0, 1):
            os.unlink(full)
            raise ValueError("workspace quota exceeded")
        files.append(norm)
    elif action == "upload":
        if not selector or not text:
            raise ValueError("upload needs selector and workspace path in text")
        norm, full = _resolve(text)
        if not os.path.isfile(full):
            raise ValueError("upload file not found")
        page.set_input_files(selector, full, timeout=timeout * 1000)
    elif action in ("content", "inspect"):
        pass
    elif action == "eval":
        value = page.evaluate(text)
        if not isinstance(value, str):
            value = json.dumps(value, ensure_ascii=False, default=str)
        eval_value = value[:MAX_TEXT]
    else:
        raise ValueError("unsupported action")
    state = "SUCCEEDED"
    result = {"state": state, "action": action, "url": page.url,
              "title": (page.title() or "")[:300],
              "text": (page.inner_text("body") or "")[:MAX_TEXT]}
    if eval_value is not None:
        result["value"] = eval_value
    result["blocked_requests"] = BLOCKED["n"] - blocked_before
    if action in ("screenshot", "pdf"):
        result["files"] = {"outputs": _manifest_outputs(files)}
    elif files:
        result["files"] = {"outputs": _manifest_outputs(files)}
    return result


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code, obj):
        raw = json.dumps(obj, ensure_ascii=False).encode()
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

    def do_GET(self):
        if self.path == "/health":
            return self._send(200, {"status": "ok",
                                    "capabilities": ["browser", "files", "cancel"]})
        denied = self._denied()
        if denied:
            return self._send(*denied)
        parts = urlsplit(self.path)
        if parts.path != "/files":
            return self._send(404, {"error": "not found"})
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
                return self._send(400, {"error": "invalid path"})
            if len(raw) > MAX_FILE:
                return self._send(413, {"error": "file too large"})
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
        for root, _dirs, names in os.walk(
                WORKDIR if base == "." else os.path.join(WORKDIR, base)):
            for name in names:
                full = os.path.join(root, name)
                if os.path.islink(full):
                    continue
                if len(items) >= MAX_FILES:
                    break
                items.append(_manifest(os.path.relpath(full, WORKDIR), full))
        return self._send(200, {"items": items})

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
            return self._send(400, {"error": "invalid path"})
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_FILE:
            return self._send(413, {"error": "file too large"})
        raw = self.rfile.read(n) if n else b""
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
                return self._send(200, {"state": "already_finished"})
            CANCELLED.add(key)
            return self._send(200, {"state": "cancel_requested"})
        if self.path != "/browser/action":
            return self._send(404, {"error": "not found"})
        n = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            return self._send(400, {"error": "invalid json"})
        key = str(body.get("invocation_key") or "")
        if key and key in RESULTS:
            return self._send(200, RESULTS[key])
        with LOCK:
            if key and key in RESULTS:
                return self._send(200, RESULTS[key])
            if key and key in CANCELLED:
                CANCELLED.discard(key)
                result = {"state": "CANCELLED", "action": body.get("action"),
                          "error": "cancelled before start", "text": ""}
                RESULTS[key] = result
                return self._send(200, result)
            if key and key in INFLIGHT:
                return self._send(409, {"error": "invocation in progress",
                                        "code": "TOOL_INVOCATION_CONFLICT"})
            if key:
                INFLIGHT.add(key)
            try:
                result = _on_loop(lambda: _act(body), TIMEOUT + 15)
            except TimeoutError as exc:
                result = {"state": "UNKNOWN", "action": body.get("action"),
                          "error": "browser action timed out", "text": ""}
            except Exception as exc:
                result = {"state": "FAILED", "action": body.get("action"),
                          "error": "%s: %s" % (type(exc).__name__, exc),
                          "text": ""}
            if key:
                INFLIGHT.discard(key)
                RESULTS[key] = result
        return self._send(200, result)


ThreadingHTTPServer(("0.0.0.0", 8099), H).serve_forever()
'''


def start(session_id, namespace=None, fence=0, *, image=None, allow_hosts=None,
          timeout_seconds=None, memory_limit="1Gi", memory_request="256Mi",
          cpu_limit="1", cpu_request="100m", max_file_bytes=None,
          max_files=None, max_total_bytes=None, max_text_bytes=None,
          max_download_bytes=None):
    """Start the Browser runtime Pod; returns ref/address/token.

    ``allow_hosts=None`` keeps the platform allowlist.  An explicit empty
    list means deny all (used when a Tool Version narrows the allowlist to
    nothing), which cannot be expressed by an empty ``BROWSER_ALLOW``.
    """
    if allow_hosts is None:
        allow_value = ",".join(tool_runtime.config.BROWSER_ALLOW)
        deny_all = False
    else:
        allow_value = ",".join(allow_hosts)
        deny_all = not allow_hosts
    timeout_value = (tool_runtime.config.BROWSER_TOOL_TIMEOUT_SECONDS
                     if timeout_seconds is None else int(timeout_seconds))
    return tool_runtime._start_with_server(
        session_id, SERVER_BROWSER, image=image or _browser_image(),
        env_extra={"PLAYWRIGHT_BROWSERS_PATH": "/ms-playwright",
                   "HOME": "/tmp",
                   "XDG_CONFIG_HOME": "/tmp",
                   "TMPDIR": "/tmp",
                   "BROWSER_ALLOW": allow_value,
                   "BROWSER_DENY_ALL": "1" if deny_all else "0",
                   "BROWSER_NO_PROXY": ",".join(tool_runtime.config.BROWSER_NO_PROXY),
                   "BROWSER_PROXY": tool_runtime.config.EGRESS_PROXY,
                   "BROWSER_TIMEOUT": str(
                       max(5, min(120, timeout_value))),
                   "BROWSER_VIEWPORT": tool_runtime.config.BROWSER_VIEWPORT,
                   "AGENTONE_TOOL_MAX_FILE_BYTES": str(int(
                       max_file_bytes or tool_runtime.config.WORKSPACE_FILE_MAX_BYTES)),
                   "AGENTONE_TOOL_MAX_FILES": str(int(max_files or 128)),
                   "AGENTONE_TOOL_MAX_TOTAL_BYTES": str(int(
                       max_total_bytes or 64 * 1024 * 1024)),
                   "BROWSER_MAX_TEXT_BYTES": str(int(
                       max_text_bytes or tool_runtime.config.BROWSER_MAX_TEXT_BYTES)),
                   "BROWSER_MAX_DOWNLOAD_BYTES": str(int(
                       max_download_bytes or tool_runtime.config.BROWSER_MAX_DOWNLOAD_BYTES))},
        memory_limit=memory_limit, memory_request=memory_request,
        cpu_limit=cpu_limit, cpu_request=cpu_request,
        extra_volumes=[("shm", "/dev/shm")], namespace=namespace,
        fence=fence)


def _browser_image():
    return tool_runtime.config.BROWSER_RUNTIME_IMAGE


def action(address, body, token=None, timeout=120, invocation_key=None,
           fence=None):
    payload = dict(body)
    payload["invocation_key"] = invocation_key
    data = json.dumps(payload).encode()
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    if fence is not None:
        headers["X-AgentOne-Fence"] = str(int(fence))
    with tool_runtime._request(address, "/browser/action", "POST", data,
                               headers, timeout) as response:
        return json.loads(response.read() or b"{}")
