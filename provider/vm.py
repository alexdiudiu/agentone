import base64
import contextlib
import http.client
import json
import socket
from types import SimpleNamespace

from .adapter import DockerAdapter
from .cube import CubeAdapter

BASE_HASH = "b3296484e362ba2e713489a5de6225c719d9500962bde25d15f2f21e512c7658"
BASE_NAME = "ubuntu-24.04-minimal-cloudimg-amd64.img"
VM_MEMORY_MB = 768


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self, path, timeout=180):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


class VMInstance:
    def __init__(self, adapter, lease, info):
        self.adapter, self.lease, self.info = adapter, lease, info
        self.id = info["domain"]

    def start(self):
        pass

    def exec_run(self, args):
        result = self.adapter.request("exec", self.lease, args=list(args))
        return SimpleNamespace(exit_code=result["exit_code"], output=base64.b64decode(result["output"], validate=True))


class VMAdapter:
    def __init__(self, path="/run/agentone-vm/broker.sock"):
        self.path = path

    def request(self, operation, lease=None, **data):
        body = {"op": operation, **data}
        if lease is not None:
            body["lease"] = {"id": lease["id"], "execution_id": lease["execution_id"]}
        with contextlib.closing(UnixHTTP(self.path, timeout=180 if operation == "create" else 30)) as connection:
            connection.request("POST", "/op", json.dumps(body), {"Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read(2 * 1024 * 1024 + 1)
        if len(raw) > 2 * 1024 * 1024:
            raise ValueError("VM broker response too large")
        value = json.loads(raw)
        if not value.get("ok"):
            raise RuntimeError("VM broker operation failed: " + str(value.get("error")))
        return value["result"]

    def create(self, lease):
        info = self.request("create", lease)
        if info.get("image_sha256") != BASE_HASH:
            raise ValueError("VM base image mismatch")
        return VMInstance(self, lease, info)

    def put_file(self, instance, name, data):
        return DockerAdapter.put_file(self, instance, name, data)

    def get_file(self, instance, name):
        return DockerAdapter.get_file(self, instance, name)

    def start_job(self, instance, delay):
        return CubeAdapter.start_job(self, instance, delay)

    def job_state(self, instance):
        return CubeAdapter.job_state(self, instance)

    def evidence(self, instance):
        info = self.request("ping", instance.lease)
        if info.get("cpu") != 1 or [x[1] for x in info.get("interfaces", [])] != ["lo"]:
            raise ValueError("VM CPU/network configuration drift")
        if info.get("uid") != 1000 or not 0 < info.get("memory_kb", 0) < VM_MEMORY_MB * 1024:
            raise ValueError("VM guest identity/memory configuration drift")
        info.update({"configured_memory_mb": VM_MEMORY_MB, "boot_ms": instance.info["boot_ms"],
                     "image_sha256": BASE_HASH})
        return info

    def destroy(self, lease):
        self.request("destroy", lease)

    def list_managed(self):
        return self.request("list")
