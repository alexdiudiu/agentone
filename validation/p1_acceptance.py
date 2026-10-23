#!/usr/bin/env python3
"""在已授权测试服务器本地执行；读取身份文件但不输出或保存令牌。"""
import concurrent.futures
import hashlib
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path("/opt/agent-one-lab")
USERS = json.loads(Path("/etc/agent-one-lab/users.json").read_text())
BASE = "http://127.0.0.1:18100"
RUN = uuid.uuid4().hex[:12]
RESULT = {"run": RUN, "checks": [], "executions": []}


def api(method, path, body=None, uid="user-a", key=None, expected=200, binary=False):
    headers = {"Content-Type": "application/json"}
    if uid:
        headers["Authorization"] = "Bearer " + USERS[uid]["token"]
    if key:
        headers["Idempotency-Key"] = key
    req = Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, headers=headers, method=method)
    try:
        with urlopen(req, timeout=10) as response:
            status, raw = response.status, response.read()
    except HTTPError as error:
        status, raw = error.code, error.read()
    assert status == expected, (method, path, status, raw[:1000].decode(errors="replace"))
    return raw if binary else json.loads(raw)


def create(**kwargs):
    result = api("POST", "/api/v1/executions", kwargs, key=RUN + "-" + uuid.uuid4().hex, expected=202)
    RESULT["executions"].append(result["id"])
    return result["id"]


def wait(eid, state=None, timeout=50):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        row = api("GET", "/api/v1/executions/" + eid)
        if state and row["state"] == state:
            return row
        if not state and row["state"] in {"SUCCEEDED", "FAILED", "CANCELED"} and all(x["state"] == "RELEASED" for x in row["leases"]):
            return row
        time.sleep(0.2)
    raise AssertionError(("Execution wait timeout", eid, row))


def check(name, details=True):
    RESULT["checks"].append({"name": name, "passed": True, "details": details})
    print("PASS:", name, flush=True)


def main():
    health = api("GET", "/health", uid=None)
    RESULT["revision"] = health["revision"]
    api("GET", "/api/v1/executions", uid=None, expected=401)
    api("GET", "/api/v1/admin/runtime-leases", expected=403)
    for kind in ("unsupported",):  # 未声明的运行时必须拒绝。
        api("POST", "/api/v1/executions", {"runtime_kind": kind}, key=RUN + kind, expected=422)
    api("POST", "/api/v1/executions", {"command": "anything"}, key=RUN + "extra", expected=422)
    check("authentication_admin_boundary_unsupported_runtime")

    # 同用户并发重试不能产生多个实例或重复任务。
    key = RUN + "-idem"
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        copies = list(pool.map(lambda _: api("POST", "/api/v1/executions", {}, key=key, expected=202), range(12)))
    ids = {r["id"] for r in copies}
    assert len(ids) == 1, ids
    eid = ids.pop()
    RESULT["executions"].append(eid)
    api("POST", "/api/v1/executions", {"timeout_seconds": 2}, key=key, expected=409)
    done = wait(eid)
    assert done["state"] == "SUCCEEDED", done
    check("concurrent_idempotency_and_payload_conflict", {"id": eid, "requests": 12})

    for suffix in ("", "/events", "/artifacts"):
        api("GET", "/api/v1/executions/" + eid + suffix, uid="user-b", expected=404)
    api("POST", "/api/v1/executions/" + eid + "/cancel", uid="user-b", expected=404)
    artifacts = api("GET", "/api/v1/executions/" + eid + "/artifacts")
    assert len(artifacts) == 2
    for artifact in artifacts:
        path = "/api/v1/artifacts/" + artifact["id"] + "/download"
        api("GET", path, uid="user-b", expected=404)
        raw = api("GET", path, binary=True)
        assert hashlib.sha256(raw).hexdigest() == artifact["sha256"]
        if artifact["name"] == "summary.json":
            assert json.loads(raw) == json.loads((ROOT / "validation/p0/workload/expected.json").read_text())
    events = api("GET", "/api/v1/executions/" + eid + "/events")
    assert events and api("GET", f"/api/v1/executions/{eid}/events?after={events[-1]['seq']}") == []
    check("tenant_isolation_artifact_hash_and_event_cursor")

    running = create(startup_delay_seconds=30, timeout_seconds=60)
    wait(running, "RUNNING")
    queued = create()
    assert api("GET", "/api/v1/executions/" + queued)["state"] == "QUEUED"
    active = [x for x in api("GET", "/api/v1/admin/runtime-leases", uid="admin") if x["state"] != "RELEASED"]
    assert len(active) == 1
    api("POST", "/api/v1/executions/" + queued + "/cancel")
    canceled = wait(queued)
    assert canceled["state"] == "CANCELED" and canceled["leases"] == []
    api("POST", "/api/v1/executions/" + running + "/cancel")
    assert wait(running)["state"] == "CANCELED"
    check("capacity_one_queue_cancel_and_running_cancel")

    timed = create(startup_delay_seconds=10, timeout_seconds=1)
    done = wait(timed)
    assert done["state"] == "FAILED" and done["error"] == "EXECUTION_TIMEOUT", done
    assert done["jobs"][0]["state"] == "TIMED_OUT"
    check("real_process_timeout_and_release")

    interrupted = create(startup_delay_seconds=30, timeout_seconds=60)
    wait(interrupted, "RUNNING")
    config = ROOT / "deploy/p1/compose.yaml"
    args = ["docker", "compose", "--env-file", str(config.parent / ".env"), "-f", str(config)]
    # 显式排除调用 shell 的旧部署变量，避免覆盖当前 .env 后回到旧镜像。
    deploy_env = {k: v for k, v in os.environ.items() if k not in {"PROVIDER_IMAGE", "PROVIDER_REVISION", "DOCKER_GID"}}
    cid = subprocess.check_output(args + ["ps", "-q", "worker"], text=True, env=deploy_env).strip()
    subprocess.run(["docker", "kill", "--signal", "KILL", cid], check=True, capture_output=True)
    subprocess.run(args + ["up", "-d", "worker"], check=True, capture_output=True, env=deploy_env)
    done = wait(interrupted)
    assert done["state"] == "FAILED" and done["error"] == "WORKER_RESTARTED", done
    check("worker_sigkill_restart_persistent_reconciliation")

    repeated = []
    for _ in range(10):
        item = create()
        done = wait(item)
        assert done["state"] == "SUCCEEDED", done
        repeated.append(item)
    check("ten_sequential_real_container_executions", {"count": len(repeated)})
    leases = api("GET", "/api/v1/admin/runtime-leases", uid="admin")
    assert all(row["state"] == "RELEASED" for row in leases), leases
    remaining = subprocess.check_output(["docker", "ps", "-aq", "--filter", "label=agentone.provider=single-node-p1"], text=True).strip()
    assert not remaining, remaining
    check("all_leases_released_and_no_task_container_residue")


if __name__ == "__main__":
    os.umask(0o077)
    target = Path(os.environ.get("PROVIDER_ACCEPTANCE_OUTPUT", str(ROOT / "evidence/p1/api-acceptance.json")))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        main()
        RESULT["passed"] = True
    except Exception as error:
        RESULT["passed"] = False
        RESULT["error"] = str(error)
        raise
    finally:
        target.write_text(json.dumps(RESULT, ensure_ascii=False, indent=2) + "\n")
