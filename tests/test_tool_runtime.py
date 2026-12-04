"""Local protocol checks for the embedded Tool Runtime server.

The server is executed in a subprocess exactly as the Pod runs it, so auth,
dedupe, workspace persistence and the file protocol are exercised without a
cluster.  It binds the fixed runtime port 8099; tests skip if unavailable.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import tempfile
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

TOKEN = "test-token"
PORT = 8099


def _free():
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("127.0.0.1", PORT))
        return True
    except OSError:
        return False
    finally:
        s.close()


@unittest.skipUnless(_free(), "tool runtime port 8099 is in use")
class ToolRuntimeServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workdir = tempfile.mkdtemp(prefix="agentone-tool-test-")
        env = dict(os.environ, AGENTONE_TOOL_TOKEN=TOKEN,
                   AGENTONE_TOOL_WORKDIR=cls.workdir)
        code = ("from agentone.tool_runtime import SERVER\n"
                "exec(compile(SERVER, '<server>', 'exec'))\n")
        cls.proc = subprocess.Popen([sys.executable, "-c", code], env=env,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/health" % PORT,
                                       timeout=1).read()
                return
            except Exception:
                time.sleep(0.2)
        cls.proc.kill()
        raise RuntimeError("tool runtime did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.kill()
        cls.proc.wait(timeout=10)
        shutil.rmtree(cls.workdir, ignore_errors=True)

    def _call(self, method, path, data=None, token=TOKEN, ctype="application/json"):
        headers = {"Content-Type": ctype}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request("http://127.0.0.1:%d%s" % (PORT, path),
                                     data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def _execute(self, code, key=None, token=TOKEN):
        body = json.dumps({"code": code, "invocation_key": key}).encode()
        status, raw = self._call("POST", "/execute", body, token=token)
        return status, json.loads(raw or b"{}")

    def test_auth_required(self):
        self.assertEqual(self._call("POST", "/execute", b"{}", token=None)[0], 401)
        self.assertEqual(self._call("POST", "/execute", b"{}", token="bad")[0], 401)
        self.assertEqual(self._call("GET", "/files", token=None)[0], 401)

    def test_state_and_dedupe(self):
        self.assertEqual(self._execute("x = 41")[0], 200)
        status, result = self._execute("print(x + 1)")
        self.assertEqual((status, result["stdout"]), (200, "42\n"))
        key = "dedupe-1"
        counter = "p='cnt';import os;n=int(open(p).read()) if os.path.exists(p) else 0;open(p,'w').write(str(n+1));print(n+1)"
        first = self._execute(counter, key=key)[1]
        second = self._execute(counter, key=key)[1]
        self.assertEqual(first["stdout"], second["stdout"])
        self.assertEqual(self._execute("print(open('cnt').read())")[1]["stdout"].strip(), "1")

    def test_files_and_manifest(self):
        status, raw = self._call(
            "PUT", "/files?path=dir/note.txt", b"hello", ctype="application/octet-stream")
        self.assertEqual(status, 200)
        manifest = json.loads(raw)["file"]
        self.assertEqual(manifest["size"], 5)
        status, items = self._call("GET", "/files?prefix=dir")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(items)["items"][0]["path"], "dir/note.txt")
        status, raw = self._call("GET", "/files?path=dir/note.txt")
        self.assertEqual((status, raw), (200, b"hello"))
        status, result = self._execute(
            "print(open('dir/note.txt').read())")
        self.assertEqual(result["stdout"], "hello\n")
        status, raw = self._call(
            "POST", "/execute",
            json.dumps({"code": "open('dir/out.bin','wb').write(b'abc')\nprint('ok')",
                        "files": {"outputs": ["dir/out.bin"]}}).encode())
        out = json.loads(raw)["files"]["outputs"][0]
        self.assertEqual(out["path"], "dir/out.bin")
        self.assertEqual(out["size"], 3)
        self.assertEqual(len(out["sha256"]), 64)

    def test_concurrent_same_key_executes_once(self):
        key = "concurrent-" + os.urandom(4).hex()
        code = ("import os\np='ccnt'\n"
                "n=int(open(p).read()) if os.path.exists(p) else 0\n"
                "open(p,'w').write(str(n+1))\nimport time\ntime.sleep(1)\n")
        results = []

        def worker():
            results.append(self._execute(code, key=key))

        threads = [threading.Thread(target=worker) for _ in range(2)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual([r[0] for r in results], [200, 200])
        status, result = self._execute("print(open('ccnt').read())")
        self.assertEqual(result["stdout"].strip(), "1")

    def test_symlink_upload_cannot_escape(self):
        target = os.path.join(tempfile.mkdtemp(prefix="outside-"), "victim")
        with open(target, "w") as f:
            f.write("original")
        link = os.path.join(self.workdir, "evil.part")
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        status, _ = self._call("PUT", "/files?path=evil", b"attacker",
                               ctype="application/octet-stream")
        self.assertEqual(status, 200)
        self.assertEqual(open(target).read(), "original")
        self.assertEqual(self._call("GET", "/files?path=evil")[1], b"attacker")

    def test_paths_and_cancel(self):
        for bad in ("../escape", "/abs", "a/../../b", "x\\y", "x\x00y"):
            status, _ = self._call(
                "PUT", "/files?path=" + urllib.parse.quote(bad), b"x",
                ctype="application/octet-stream")
            self.assertEqual(status, 400, bad)
        status, raw = self._call(
            "POST", "/cancel", b'{"invocation_key":"never"}')
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(raw)["state"], "cancel_requested")


@unittest.skipUnless(_free(), "tool runtime port 8099 is in use")
class BrowserRuntimeServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workdir = tempfile.mkdtemp(prefix="agentone-browser-test-")
        env = dict(os.environ, AGENTONE_TOOL_TOKEN=TOKEN,
                   AGENTONE_TOOL_WORKDIR=cls.workdir)
        code = ("from agentone.browser_runtime import SERVER_BROWSER\n"
                "exec(compile(SERVER_BROWSER, '<server>', 'exec'))\n")
        cls.proc = subprocess.Popen([sys.executable, "-c", code], env=env,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/health" % PORT,
                                       timeout=1).read()
                return
            except Exception:
                time.sleep(0.2)
        cls.proc.kill()
        raise RuntimeError("browser runtime did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.kill()
        cls.proc.wait(timeout=10)
        shutil.rmtree(cls.workdir, ignore_errors=True)

    def test_auth_and_files(self):
        def call(method, path, data=None, token=TOKEN):
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = "Bearer " + token
            req = urllib.request.Request(
                "http://127.0.0.1:%d%s" % (PORT, path), data=data,
                method=method, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read()

        self.assertEqual(call("GET", "/files", token=None)[0], 401)
        status, raw = call("PUT", "/files?path=uploads/in.txt", b"abc")
        self.assertEqual(status, 200)
        status, raw = call("GET", "/files?path=uploads/in.txt")
        self.assertEqual((status, raw), (200, b"abc"))
        status, raw = call("GET", "/files?prefix=uploads")
        self.assertEqual(json.loads(raw)["items"][0]["path"], "uploads/in.txt")
        self.assertEqual(call("PUT", "/files?path=../x", b"x")[0], 400)


@unittest.skipUnless(_free(), "tool runtime port 8099 is in use")
class ExpiredTokenAndFenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workdir = tempfile.mkdtemp(prefix="agentone-expiry-test-")
        cls.token = "secret.%d" % int(time.time() - 10)
        env = dict(os.environ, AGENTONE_TOOL_TOKEN=cls.token,
                   AGENTONE_TOOL_FENCE="5",
                   AGENTONE_TOOL_MAX_TOTAL_BYTES="10",
                   AGENTONE_TOOL_WORKDIR=cls.workdir)
        code = ("from agentone.tool_runtime import SERVER\n"
                "exec(compile(SERVER, '<server>', 'exec'))\n")
        cls.proc = subprocess.Popen([sys.executable, "-c", code], env=env,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/health" % PORT,
                                       timeout=1).read()
                return
            except Exception:
                time.sleep(0.2)
        cls.proc.kill()
        raise RuntimeError("tool runtime did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.kill()
        cls.proc.wait(timeout=10)
        shutil.rmtree(cls.workdir, ignore_errors=True)

    def _get(self, fence):
        headers = {"Authorization": "Bearer " + self.token}
        if fence is not None:
            headers["X-AgentOne-Fence"] = str(fence)
        req = urllib.request.Request("http://127.0.0.1:%d/files" % PORT,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_expired_token_rejected(self):
        status, body = self._get(9)
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body).get("code"), "TOKEN_EXPIRED")

    def test_stale_fence_rejected(self):
        # Expiry dominates this request; fence isolation lives in
        # ValidFenceTests below.
        self.assertEqual(self._get(4)[0], 401)


@unittest.skipUnless(_free(), "tool runtime port 8099 is in use")
class ValidFenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workdir = tempfile.mkdtemp(prefix="agentone-fence-test-")
        cls.token = "secret.%d" % (int(time.time()) + 3600)
        env = dict(os.environ, AGENTONE_TOOL_TOKEN=cls.token,
                   AGENTONE_TOOL_FENCE="5",
                   AGENTONE_TOOL_MAX_TOTAL_BYTES="10",
                   AGENTONE_TOOL_WORKDIR=cls.workdir)
        code = ("from agentone.tool_runtime import SERVER\n"
                "exec(compile(SERVER, '<server>', 'exec'))\n")
        cls.proc = subprocess.Popen([sys.executable, "-c", code], env=env,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/health" % PORT,
                                       timeout=1).read()
                return
            except Exception:
                time.sleep(0.2)
        cls.proc.kill()
        raise RuntimeError("tool runtime did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.kill()
        cls.proc.wait(timeout=10)
        shutil.rmtree(cls.workdir, ignore_errors=True)

    def _get(self, fence):
        headers = {"Authorization": "Bearer " + self.token}
        if fence is not None:
            headers["X-AgentOne-Fence"] = str(fence)
        req = urllib.request.Request("http://127.0.0.1:%d/files" % PORT,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_stale_fence_rejected(self):
        status, body = self._get(4)
        self.assertEqual(status, 409)
        self.assertEqual(json.loads(body).get("code"), "TOOL_LEASE_STALE")

    def test_current_fence_allowed(self):
        self.assertEqual(self._get(5)[0], 200)
        self.assertEqual(self._get(9)[0], 200)

    def test_workspace_quota_enforced(self):
        headers = {"Authorization": "Bearer " + self.token,
                   "X-AgentOne-Fence": "9",
                   "Content-Type": "application/octet-stream"}
        req = urllib.request.Request(
            "http://127.0.0.1:%d/files?path=big.bin" % PORT,
            data=b"x" * 11, method="PUT", headers=headers)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 413)
