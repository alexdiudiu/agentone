"""CubeSandbox v0.7.3 的受控 REST/代码解释器适配器。"""
import base64
import json
import os
import re
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from .adapter import DockerAdapter

TEMPLATE = "tpl-89d2341fdf174a0bb6897b13"
FINGERPRINT = "98f409dec64d4e7e43c4ff3fe79876360d9e0fa009e26c9c994d900a55264039"
CUBE_IMAGE = "cube-sandbox-cn.tencentcloudcr.com/cube-sandbox/sandbox-code@sha256:467494c38f3c335e42d590e23d5cbb00dc15c2627c9da4f7e7f3bd9f4ec18c5e"
SCOPE = "agentone-single-node-p2"


class UncertainCreate(RuntimeError):
    pass


class CubeInstance:
    def __init__(self, adapter, sid):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", sid):
            raise ValueError("Invalid Cube sandbox id")
        self.adapter, self.id = adapter, sid

    def start(self):
        pass  # CubeAPI 创建成功时实例已启动；资源核验由 create 完成。

    def exec_run(self, args):
        # 只由受信任 Adapter 构造 argv；代码解释器用于传输，不接受外部命令。
        code = """import subprocess,base64,json
p=subprocess.run(%r,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=8)
print('AGENTONE_RESULT:'+json.dumps({'exit_code':p.returncode,'output':base64.b64encode(p.stdout).decode()}))
""" % list(args)
        result = self.adapter.execute(self.id, code)
        return SimpleNamespace(exit_code=result["exit_code"], output=base64.b64decode(result["output"], validate=True))


class CubeAdapter:
    def __init__(self, root=None, endpoint="http://127.0.0.1:3000", proxy="http://127.0.0.1"):
        self.root = Path(root or os.environ.get("PROVIDER_DATA", "/data")) / "cube-intents"
        self.root.mkdir(parents=True, exist_ok=True)
        self.endpoint, self.proxy = endpoint, proxy
        self.opener = build_opener(ProxyHandler({}))

    def request(self, method, path, body=None, missing_ok=False):
        req = Request(self.endpoint + path, data=json.dumps(body).encode() if body is not None else None,
                      headers={"Content-Type": "application/json"}, method=method)
        try:
            with self.opener.open(req, timeout=20) as response:
                raw = response.read(2 * 1024 * 1024 + 1)
                if len(raw) > 2 * 1024 * 1024:
                    raise ValueError("Cube response exceeds limit")
                return json.loads(raw) if raw else None
        except HTTPError as error:
            if error.code == 404 and missing_ok:
                return None
            raise

    def execute(self, sid, code):
        req = Request(self.proxy + "/execute", data=json.dumps({"code": code, "language": "python"}).encode(),
                      headers={"Content-Type": "application/json", "Host": f"49999-{sid}.cube.app"})
        with self.opener.open(req, timeout=15) as response:
            raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("Guest response exceeds limit")
        stdout, ended = "", False
        for line in raw.splitlines():
            event = json.loads(line)
            if event.get("type") == "error":
                raise RuntimeError("Guest control operation failed")
            if event.get("type") == "stdout":
                stdout += event.get("text", "")
            if event.get("type") == "end_of_execution":
                ended = True
        if not ended or not stdout.startswith("AGENTONE_RESULT:"):
            raise RuntimeError("Guest result incomplete")
        return json.loads(stdout.removeprefix("AGENTONE_RESULT:").strip())

    def template(self):
        info = self.request("GET", "/templates/" + TEMPLATE)
        annotations = info.get("createRequest", {}).get("annotations", {})
        if info.get("status") != "READY" or annotations.get("cube.master.template.spec_fingerprint") != FINGERPRINT:
            raise RuntimeError("Cube template drift or not READY")
        replicas = info.get("replicas", [])
        if not replicas or any(r.get("spec") != "cpu=2000m,mem=2000Mi" or r.get("status") != "READY" for r in replicas):
            raise RuntimeError("Cube template resources drift")

    def list_managed(self):
        return [x for x in self.request("GET", "/sandboxes")
                if x.get("metadata", {}).get("agentone.provider") == SCOPE]

    def matching(self, lease):
        return [x for x in self.list_managed() if x.get("metadata", {}).get("agentone.lease") == lease["id"]]

    def intent_path(self, lease):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", lease["id"]):
            raise ValueError("Invalid lease id")
        return self.root / (lease["id"] + ".json")

    def save_intent(self, lease, state, sid=None):
        target = self.intent_path(lease)
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps({"state": state, "sandbox_id": sid, "at": time.time()}))
        temp.replace(target)

    def create(self, lease):
        self.template()
        matches = self.matching(lease)
        if len(matches) > 1:
            raise RuntimeError("Duplicate Cube instances require reconciliation")
        if matches:
            sid = matches[0]["sandboxID"]
        else:
            path = self.intent_path(lease)
            if path.exists():
                previous = json.loads(path.read_text())
                if previous["state"] != "rejected":
                    raise UncertainCreate("Creation already attempted; waiting for reconciliation")
            self.save_intent(lease, "pending")
            try:
                response = self.request("POST", "/sandboxes", {
                    "templateID": TEMPLATE, "timeout": 600, "allow_internet_access": False,
                    "network": {"denyOut": ["0.0.0.0/0", "::/0"]},
                    "metadata": {"agentone.provider": SCOPE, "agentone.lease": lease["id"],
                                 "agentone.execution": lease["execution_id"]},
                })
                sid = response["sandboxID"]
            except HTTPError as error:
                if error.code in {400, 404, 422}:
                    self.save_intent(lease, "rejected")
                raise
        self.save_intent(lease, "confirmed", sid)
        info = self.request("GET", "/sandboxes/" + sid)
        self.check_owner(info, lease)
        if info.get("templateID") != TEMPLATE or info.get("cpuCount") != 2 or info.get("memoryMB") != 2000:
            raise RuntimeError("Cube instance resource/template mismatch")
        return CubeInstance(self, sid)

    @staticmethod
    def check_owner(info, lease):
        metadata = info.get("metadata", {})
        if metadata.get("agentone.provider") != SCOPE or metadata.get("agentone.lease") != lease["id"]:
            raise RuntimeError("Cube instance ownership mismatch")

    def put_file(self, instance, name, data):
        return DockerAdapter.put_file(self, instance, name, data)

    def get_file(self, instance, name):
        return DockerAdapter.get_file(self, instance, name)

    def start_job(self, instance, delay):
        wrapper = """import subprocess,time,pathlib
time.sleep(%d)
with open('/workspace/job.log','wb') as out:
 p=subprocess.run(['python3','-I','-B','/workspace/analyze.py'],stdout=out,stderr=subprocess.STDOUT)
target=pathlib.Path('/workspace/job.exit'); temp=target.with_suffix('.tmp')
temp.write_text(str(p.returncode)); temp.replace(target)
""" % delay
        code = "import subprocess; subprocess.Popen(['python3','-I','-c',%r],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)" % wrapper
        result = instance.exec_run(["python3", "-I", "-c", code])
        if result.exit_code:
            raise RuntimeError("Cube job start failed")
        return instance

    def job_state(self, instance):
        code = "import pathlib,json; p=pathlib.Path('/workspace/job.exit'); print(json.dumps({'Running':not p.exists(),'ExitCode':int(p.read_text()) if p.exists() else None}))"
        result = instance.exec_run(["python3", "-I", "-c", code])
        if result.exit_code:
            raise RuntimeError("Cube job inspection failed")
        return json.loads(result.output)

    def evidence(self, instance):
        code = """import json,platform,socket
checks={}
for addr in [('192.168.12.215',3000),('1.1.1.1',443)]:
 try:
  s=socket.create_connection(addr,timeout=0.5);s.close();checks[str(addr)]='REACHABLE'
 except OSError as e: checks[str(addr)]=type(e).__name__
print(json.dumps({'kernel':platform.release(),'network_checks':checks}))
"""
        result = instance.exec_run(["python3", "-I", "-c", code])
        if result.exit_code:
            raise RuntimeError("Cube isolation probe failed")
        info = json.loads(result.output)
        if "REACHABLE" in info["network_checks"].values():
            raise RuntimeError("Cube egress policy is not enforced")
        return info

    def destroy(self, lease):
        matches = self.matching(lease)
        path = self.intent_path(lease)
        previous = json.loads(path.read_text()) if path.exists() else {}
        if not matches and previous.get("state") == "pending":
            raise UncertainCreate("Creation may be in flight; capacity remains reserved")
        for match in matches:
            sid = match["sandboxID"]
            current = self.request("GET", "/sandboxes/" + sid, missing_ok=True)
            if current is not None:
                self.check_owner(current, lease)
                self.request("DELETE", "/sandboxes/" + sid, missing_ok=True)
        if self.matching(lease):
            raise RuntimeError("Cube instance remains after deletion")
        self.save_intent(lease, "released")
