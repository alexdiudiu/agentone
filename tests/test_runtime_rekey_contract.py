"""v71 runtime rekey contract: scope, proofs, API channels and BYO client."""
import base64
import importlib.util
import json
import pathlib
import sys
import types

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agentone import config, runtime_credentials, workload_token


JOB = {
    "id": "job-1", "tenant": "owner-1", "tenant_id": "tenant-1",
    "fence_token": 2, "runtime_ref": "runtime-1", "state": "RUNNING",
    "payload": {
        "kind": "agent_turn", "agent_id": "agent-1",
        "application_id": "app-1", "end_user_id": "end-1",
        "identity_id": "sid-1", "deployment_id": "svc-1",
        "data_prefix": "agents/agent-1/", "runtime_kind": "vm"},
}


def test_reissued_token_keeps_tenant_job_scope_and_new_fence(monkeypatch):
    monkeypatch.setattr(config, "WORKLOAD_KEY", "test-key")
    monkeypatch.setattr(config, "WORKLOAD_TOKEN_TTL", 900)
    token = runtime_credentials.issue_token(JOB, JOB["payload"], fence=3)
    claims = workload_token.verify("test-key", token)
    assert claims["t"] == "owner-1"
    assert claims["a"] == "agent-1"
    assert claims["j"] == "job-1"
    assert claims["p"] == ["agents/agent-1/"]
    assert claims["r"] == ["objects", "files", "tools"]
    assert claims["app"] == "app-1"
    assert claims["eu"] == "end-1"
    assert claims["sid"] == "sid-1"
    assert claims["svc"] == "svc-1"
    assert claims["tenant_id"] == "tenant-1"
    assert claims["fence"] == "3"


def test_runtime_proof_is_bound_to_tenant_job_and_runtime(monkeypatch):
    monkeypatch.setattr(config, "WORKLOAD_KEY", "test-key")
    proof = runtime_credentials.runtime_proof("tenant-1", "job-1", "runtime-1")
    assert proof
    assert runtime_credentials.verify_runtime_proof(
        proof, "tenant-1", "job-1", "runtime-1")
    assert not runtime_credentials.verify_runtime_proof(
        proof, "tenant-2", "job-1", "runtime-1")
    assert not runtime_credentials.verify_runtime_proof(
        proof, "tenant-1", "job-2", "runtime-1")
    assert not runtime_credentials.verify_runtime_proof(
        proof, "tenant-1", "job-1", "runtime-2")
    assert not runtime_credentials.verify_runtime_proof(
        "", "tenant-1", "job-1", "runtime-1")


def test_rekey_endpoint_requires_proof_and_returns_current_fence(monkeypatch):
    from agentone.api import Handler

    monkeypatch.setattr(config, "WORKLOAD_KEY", "test-key")
    job = dict(JOB)
    handler = object.__new__(Handler)
    handler.headers = {}
    handler._body = lambda: {"job_id": "job-1"}
    handler._send = lambda code, value=None, *a, **k: setattr(
        handler, "sent", (code, value))
    handler.ledger = types.SimpleNamespace(get_privileged=lambda job_id: job)
    handler.product = types.SimpleNamespace(identity_active=lambda sid: True)

    # Old bearer token alone is not a rekey proof.
    handler.headers = {"Authorization": "Bearer old-token"}
    handler._runtime_rekey()
    assert handler.sent[0] == 403

    proof = runtime_credentials.runtime_proof("tenant-1", "job-1", "runtime-1")
    handler.headers = {"X-AgentOne-Rekey-Proof": proof}
    handler._runtime_rekey()
    code, body = handler.sent
    assert code == 200 and body["fence"] == 2
    claims = workload_token.verify("test-key", body["token"])
    assert claims["fence"] == "2" and claims["j"] == "job-1"

    # A proof for a different runtime or a terminal job is refused.
    handler.headers = {"X-AgentOne-Rekey-Proof": "wrong"}
    handler._runtime_rekey()
    assert handler.sent[0] == 403
    handler.headers = {"X-AgentOne-Rekey-Proof": proof}
    handler.ledger = types.SimpleNamespace(
        get_privileged=lambda job_id: dict(job, state="SUCCEEDED"))
    handler._runtime_rekey()
    assert handler.sent[0] == 403


def test_rekey_route_is_dispatched_from_post(monkeypatch):
    from agentone.api import Handler

    handler = object.__new__(Handler)
    handler.path = "/api/runtime/rekey"
    seen = []
    handler._runtime_rekey = lambda: seen.append(True)
    handler.do_POST()
    assert seen == [True]


def test_pool_credential_endpoint_requires_claim_and_current_fence(monkeypatch):
    from agentone import container_pool
    from agentone.api import Handler

    monkeypatch.setattr(config, "WORKLOAD_KEY", "test-key")
    monkeypatch.setattr(config, "CONTAINER_POOL_TOKEN", "pool-secret")
    job = dict(JOB, runtime_ref="pool-pod-1", runtime_kind="container")
    handler = object.__new__(Handler)
    handler._send = lambda code, value=None, *a, **k: setattr(
        handler, "sent", (code, value))
    handler.ledger = types.SimpleNamespace(get_privileged=lambda job_id: job)
    identity = {"id": "entry-1", "pod": "pool-pod-1", "state": "CLAIMED",
                "job_id": "job-1", "runner_id": "runner-1"}
    touched = []

    class FakePool:
        current = identity

        def authenticate_runner(self, token):
            if token != "runner-secret":
                raise container_pool.PoolDenied("invalid runner identity")
            return dict(self.current)

        def touch(self, pod, job_id, runner_token=None):
            if runner_token != "runner-secret":
                raise container_pool.PoolDenied("invalid runner identity")
            touched.append((pod, job_id))
            return True

    handler.pool = FakePool()

    # The shared pool token is never accepted as a runner identity.
    handler.headers = {"Authorization": "Bearer pool-secret"}
    handler.path = "/api/runtime/pool/credential?pod=pool-pod-1&job=job-1"
    handler._pool_credential()
    assert handler.sent[0] == 403

    handler.headers = {"Authorization": "Bearer runner-secret"}
    handler.path = "/api/runtime/pool/credential?pod=pool-pod-1&job=job-1&fence=2"
    handler._pool_credential()
    assert handler.sent == (204, {})
    assert touched == [("pool-pod-1", "job-1")]

    handler.path = "/api/runtime/pool/credential?pod=pool-pod-1&job=job-1&fence=1"
    handler._pool_credential()
    code, body = handler.sent
    assert code == 200 and body["fence"] == 2
    assert workload_token.verify("test-key", body["token"])["fence"] == "2"

    # During lease recovery the same-fence poll is served with 204 instead of
    # stopping the runner channel; after adoption the next poll returns fence 2.
    handler.path = "/api/runtime/pool/credential?pod=pool-pod-1&job=job-1&fence=1"
    handler.ledger = types.SimpleNamespace(
        get_privileged=lambda job_id: dict(job, state="RECOVERING", fence_token=1))
    handler._pool_credential()
    assert handler.sent == (204, {})
    handler.ledger = types.SimpleNamespace(
        get_privileged=lambda job_id: job)

    # Caller-supplied pod/job cannot redirect another runner's identity.
    handler.path = "/api/runtime/pool/credential?pod=other-pod&job=job-1"
    handler._pool_credential()
    assert handler.sent[0] == 403
    handler.path = "/api/runtime/pool/credential?pod=pool-pod-1&job=other-job"
    handler._pool_credential()
    assert handler.sent[0] == 403
    handler.path = "/api/runtime/pool/credential?job=other-job"
    handler._pool_credential()
    assert handler.sent[0] == 403

    FakePool.current = dict(identity, state="READY", job_id=None)
    handler.path = "/api/runtime/pool/credential?pod=pool-pod-1"
    handler._pool_credential()
    assert handler.sent[0] == 409
    FakePool.current = identity
    handler.headers = {"Authorization": "Bearer wrong"}
    handler.path = "/api/runtime/pool/credential?pod=pool-pod-1&job=job-1"
    handler._pool_credential()
    assert handler.sent[0] == 403


class _Recorder:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class _FakeClientModule:
    def __getattr__(self, name):
        return type(name, (_Recorder,), {})


def test_byo_runtime_mounts_private_recovery_secret(monkeypatch):
    from agentone.http_runtime import HttpContainerRuntime

    fake_kc = _FakeClientModule()
    monkeypatch.setitem(sys.modules, "kubernetes",
                        types.SimpleNamespace(client=fake_kc))
    rt = object.__new__(HttpContainerRuntime)
    rt.namespace = "agentone-runtime"
    rt.image = "unused"
    rt._client = fake_kc
    rt._specs = {}
    created = {}

    class Core:
        def create_namespaced_pod(self, namespace, body):
            created["body"] = body

        def read_namespaced_pod(self, name, namespace):
            return types.SimpleNamespace(
                status=types.SimpleNamespace(
                    pod_ip="10.0.0.5",
                    conditions=[types.SimpleNamespace(type="Ready", status="True")],
                    container_statuses=[types.SimpleNamespace(
                        image_id="docker.io/agentone/x@" + "sha256:" + "a" * 64)],
                    phase="Running"))

    rt._core = Core()
    spec = {
        "kind": "byo_image_turn", "fence": 1, "data_token": "tok",
        "data_url": "http://api", "agent_id": "a1", "turn_id": "t1",
        "session_id": "s1", "image": "docker.io/agentone/x:v1",
        "image_digest": "sha256:" + "a" * 64,
    }
    monkeypatch.setattr(config, "TASK_TIMEOUT_SECONDS", 60)
    monkeypatch.setattr(config, "REGISTRY_HOST", "")
    monkeypatch.setattr(config, "REGISTRY_PULL_SECRET", "")
    ref = rt.create("job-1234567890abcdef", "tenant-1", spec)
    body = created["body"]
    volumes = body.spec.volumes or []
    assert [v.name for v in volumes] == ["recovery-credential"]
    assert volumes[0].secret.secret_name == ref + "-recovery"
    assert volumes[0].secret.optional is True
    mount = body.spec.containers[0].volume_mounts[0]
    assert mount.mount_path == "/var/run/agentone-recovery"
    env = {item.name: item.value for item in body.spec.containers[0].env}
    assert env["AGENTONE_RECOVERY_TOKEN_FILE"] == (
        "/var/run/agentone-recovery/token")


def test_vm_cloud_init_carries_runtime_bound_rekey_proof(monkeypatch):
    from agentone.runtime import VmRuntime

    monkeypatch.setattr(config, "WORKLOAD_KEY", "test-key")
    monkeypatch.setattr(config, "WORKLOAD_TOKEN_TTL", 900)
    fake_kc = _FakeClientModule()
    monkeypatch.setitem(sys.modules, "kubernetes",
                        types.SimpleNamespace(client=fake_kc))
    rt = object.__new__(VmRuntime)
    rt.namespace = "agentone-runtime"
    rt._client = fake_kc
    captured = {}

    class Core:
        def create_namespaced_persistent_volume_claim(self, namespace, pvc):
            pass

        def create_namespaced_secret(self, namespace, secret):
            captured["userdata"] = secret.string_data["userdata"]

    class Custom:
        def create_namespaced_custom_object(self, group, version, namespace,
                                            plural, body):
            captured["vm"] = body

    rt._core = Core()
    rt._custom = Custom()
    spec = {
        "kind": "agent_turn", "agent_id": "agent-1", "tenant_id": "tenant-1",
        "data_token": "initial", "data_url": "http://api", "job_id": "job-1",
        "fence": 1, "command": "echo ok", "max_seconds": 60,
    }
    ref = rt.create("job-1", "owner-1", spec)
    assert ref == rt._name("job-1")
    userdata = captured["userdata"]
    expected = runtime_credentials.runtime_proof("tenant-1", "job-1", ref)
    assert "AGENTONE_REKEY_PROOF" in userdata
    assert expected[:10] in userdata
    assert "AGENTONE_DATA_TOKEN" in userdata
    assert captured["vm"]["spec"]["template"]["spec"]["volumes"]


def load_byo_server(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTONE_DATA_URL", "http://api")
    monkeypatch.setenv("AGENTONE_DATA_TOKEN", "old-token")
    monkeypatch.setenv("AGENTONE_JOB_ID", "job-1")
    monkeypatch.setenv("AGENTONE_RECOVERY_TOKEN_FILE", str(tmp_path / "token"))
    spec = importlib.util.spec_from_file_location(
        "byo_example_server_rekey_test",
        ROOT / "examples" / "byo_image_agent" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_byo_example_client_waits_for_recovery_file_on_fence_conflict(
        monkeypatch, tmp_path):
    module = load_byo_server(monkeypatch, tmp_path)
    token_file = tmp_path / "token"
    token_file.write_text("new-token")
    calls = []

    def raw(method, path, body, token, timeout):
        calls.append(token)
        if token == "new-token":
            return 200, {"ok": True}
        return 409, {"error": "job fence has changed"}

    monkeypatch.setattr(module, "_raw_request", raw)
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    assert module.call("POST", "/api/runtime/complete", {"state": "SUCCEEDED"}) == (
        200, {"ok": True})
    assert calls == ["old-token", "new-token"]
    assert module.TOKEN == "new-token"


def test_byo_example_client_never_resends_accepted_request(monkeypatch, tmp_path):
    module = load_byo_server(monkeypatch, tmp_path)
    (tmp_path / "token").write_text("new-token")
    calls = []

    def raw(method, path, body, token, timeout):
        calls.append(token)
        return 200, {"ok": True}

    monkeypatch.setattr(module, "_raw_request", raw)
    assert module.call("POST", "/api/runtime/complete", {}) == (200, {"ok": True})
    assert calls == ["old-token"]


def test_byo_example_client_fails_safely_without_recovery_support(
        monkeypatch, tmp_path):
    module = load_byo_server(monkeypatch, tmp_path)
    monkeypatch.setattr(module, "RECOVERY_FILE", None)
    calls = []

    def raw(method, path, body, token, timeout):
        calls.append(token)
        return 409, {"error": "job fence has changed"}

    monkeypatch.setattr(module, "_raw_request", raw)
    assert module.call("POST", "/api/runtime/complete", {}) == (
        409, {"error": "job fence has changed"})
    assert calls == ["old-token"]


def test_pool_runner_token_fence_and_recovery_write(monkeypatch, tmp_path):
    from agentone import pool_runner

    token = workload_token.sign("k", {"fence": "4"})
    assert pool_runner._token_fence(token) == "4"
    assert pool_runner._token_fence("not-a-token") is None
    target = tmp_path / "rec" / "token"
    monkeypatch.setattr(pool_runner, "RECOVERY_TOKEN_FILE", str(target))
    monkeypatch.setattr(pool_runner, "RECOVERY_DIR", str(target.parent))
    pool_runner._write_recovery("fresh")
    assert target.read_text() == "fresh"
    assert (target.stat().st_mode & 0o777) == 0o600


def test_container_adapter_uses_pool_runner_heartbeat_without_cluster_lookup(monkeypatch):
    from agentone import container_pool
    from agentone.runtime import ContainerRuntime

    class NotFound(Exception):
        status = 404

    class Core:
        def __init__(self):
            self.pods = {
                ("agentone-runtime", "task-pod-1"): types.SimpleNamespace(
                    metadata=types.SimpleNamespace(deletion_timestamp=None),
                    status=types.SimpleNamespace(phase="Running")),
            }
            self.reads = []
            self.deleted = []

        def read_namespaced_pod(self, name, namespace):
            self.reads.append((namespace, name))
            if (namespace, name) in self.pods:
                return self.pods[(namespace, name)]
            raise NotFound()

        def delete_namespaced_pod(self, name, namespace, body=None):
            self.deleted.append((namespace, name))

    states = {}

    class FakePool:
        def __init__(self, ledger):
            pass

        def pod_state(self, pod_name):
            return states.get(pod_name)

    monkeypatch.setattr(container_pool, "ContainerPool", FakePool)
    rt = object.__new__(ContainerRuntime)
    rt.namespace = "agentone-runtime"
    rt._ledger = object()
    rt._core = Core()
    rt._client = types.SimpleNamespace(V1DeleteOptions=lambda **kw: kw)
    states["pool-pod-1"] = {"state": "CLAIMED", "job_id": "j1", "fresh": True}
    assert rt.inspect("pool-pod-1") == {"status": "alive"}
    assert rt.delete("pool-pod-1") is True
    assert rt._core.reads == [] and rt._core.deleted == []

    states["pool-pod-1"] = {"state": "CLAIMED", "job_id": "j1", "fresh": False}
    assert rt.inspect("pool-pod-1") == {"status": "completed"}
    assert rt.delete("pool-pod-1") is True
    assert rt._core.reads == [] and rt._core.deleted == []

    states.clear()
    assert rt.inspect("task-pod-1") == {"status": "alive"}
    assert rt.delete("task-pod-1") is True
    assert rt._core.deleted == [("agentone-runtime", "task-pod-1")]
    assert rt.inspect("missing-pod") == {"status": "missing"}
