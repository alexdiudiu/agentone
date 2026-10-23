#!/usr/bin/env python3
"""在测试服务器运行 P2 跨后端契约验收，不输出身份令牌。"""
import concurrent.futures
import hashlib
import json
import os
import platform
import subprocess
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import p1_acceptance as p1

RESULT = {"run": p1.RUN, "checks": [], "executions": []}
p1.RESULT = RESULT
api, wait, check = p1.api, p1.wait, p1.check


def create(kind="microvm", **args):
    return p1.create(runtime_kind=kind, **args)


def files(eid):
    values = {}
    for artifact in api("GET", f"/api/v1/executions/{eid}/artifacts"):
        raw = api("GET", f"/api/v1/artifacts/{artifact['id']}/download", binary=True)
        assert hashlib.sha256(raw).hexdigest() == artifact["sha256"]
        values[artifact["name"]] = raw
    assert set(values) == {"summary.json", "report.md"}
    return values


def main():
    health = api("GET", "/health", uid=None)
    RESULT["revision"] = health["revision"]
    available = {x["runtime_kind"]: x["available"] for x in api("GET", "/api/v1/runtime-capabilities")}
    assert available == {"container": True, "microvm": True, "vm": True}, available
    api("POST", "/api/v1/executions", {"runtime_kind": "unsupported"}, key=p1.RUN + "-unsupported", expected=422)
    check("capabilities_and_unknown_runtime_fail_closed")

    micro = create()
    done = wait(micro)
    assert done["state"] == "SUCCEEDED", done
    assert done["plan"]["cpu"] == 2 and done["plan"]["memory_mb"] == 2000
    assert done["leases"][0]["provider"] == "microvm"
    evidence = [json.loads(x["detail"]) for x in api("GET", f"/api/v1/executions/{micro}/events") if x["kind"] == "BACKEND_EVIDENCE"]
    assert len(evidence) == 1 and evidence[0]["kernel"] != platform.release()
    assert "REACHABLE" not in evidence[0]["network_checks"].values()
    RESULT["guest_evidence"] = evidence[0]
    mfiles = files(micro)
    expected = json.loads((p1.ROOT / "validation/p0/workload/expected.json").read_text())
    assert json.loads(mfiles["summary.json"]) == expected
    docker = create("container")
    assert wait(docker)["state"] == "SUCCEEDED"
    assert files(docker) == mfiles
    check("same_workload_and_artifact_bytes_across_backends")
    check("dedicated_guest_kernel_resources_and_egress_checks", evidence[0])

    for suffix in ("", "/events", "/artifacts"):
        api("GET", f"/api/v1/executions/{micro}{suffix}", uid="user-b", expected=404)
    for item in api("GET", f"/api/v1/executions/{micro}/artifacts"):
        api("GET", f"/api/v1/artifacts/{item['id']}/download", uid="user-b", expected=404)
    api("POST", f"/api/v1/executions/{micro}/cancel", uid="user-b", expected=404)
    assert "backend_instance_id" not in done["leases"][0]
    check("microvm_user_ownership_and_management_details_hidden")

    key = p1.RUN + "-micro-idem"
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        copies = list(pool.map(lambda _: api("POST", "/api/v1/executions", {"runtime_kind": "microvm"}, key=key, expected=202), range(12)))
    ids = {r["id"] for r in copies}
    assert len(ids) == 1
    item = ids.pop()
    RESULT["executions"].append(item)
    assert wait(item)["state"] == "SUCCEEDED"
    check("microvm_concurrent_idempotency")

    running = create(startup_delay_seconds=30, timeout_seconds=60)
    wait(running, "RUNNING")
    queued = create("container")
    assert api("GET", f"/api/v1/executions/{queued}")["state"] == "QUEUED"
    active = [r for r in api("GET", "/api/v1/admin/runtime-leases", uid="admin") if r["state"] != "RELEASED"]
    assert len(active) == 1 and active[0]["provider"] == "microvm"
    api("POST", f"/api/v1/executions/{running}/cancel")
    assert wait(running)["state"] == "CANCELED"
    assert wait(queued)["state"] == "SUCCEEDED"
    check("shared_capacity_microvm_cancel_unblocks_container")

    running = create("container", startup_delay_seconds=30, timeout_seconds=60)
    wait(running, "RUNNING")
    queued = create()
    api("POST", f"/api/v1/executions/{queued}/cancel")
    canceled = wait(queued)
    assert canceled["state"] == "CANCELED" and not canceled["leases"]
    api("POST", f"/api/v1/executions/{running}/cancel")
    assert wait(running)["state"] == "CANCELED"
    check("queued_microvm_cancel_does_not_create_instance")

    timed = create(startup_delay_seconds=10, timeout_seconds=1)
    done = wait(timed)
    assert done["state"] == "FAILED" and done["error"] == "EXECUTION_TIMEOUT", done
    assert done["jobs"][0]["state"] == "TIMED_OUT"
    check("microvm_timeout_terminates_and_releases")

    interrupted = create(startup_delay_seconds=30, timeout_seconds=60)
    wait(interrupted, "RUNNING")
    config = p1.ROOT / "deploy/p1/compose.yaml"
    args = ["docker", "compose", "--env-file", str(config.parent / ".env"), "-f", str(config)]
    env = {k: v for k, v in os.environ.items() if k not in {"PROVIDER_IMAGE", "PROVIDER_REVISION", "DOCKER_GID"}}
    cid = subprocess.check_output(args + ["ps", "-q", "worker"], text=True, env=env).strip()
    subprocess.run(["docker", "kill", "--signal", "KILL", cid], check=True, capture_output=True)
    subprocess.run(args + ["up", "-d", "worker"], check=True, capture_output=True, env=env)
    done = wait(interrupted)
    assert done["state"] == "FAILED" and done["error"] == "WORKER_RESTARTED", done
    check("microvm_sigkill_recovery_via_persistent_lease")

    for _ in range(10):
        item = create()
        assert wait(item)["state"] == "SUCCEEDED", item
    check("ten_sequential_real_microvm_executions")

    assert all(r["state"] == "RELEASED" for r in api("GET", "/api/v1/admin/runtime-leases", uid="admin"))
    opener = build_opener(ProxyHandler({}))
    with opener.open("http://127.0.0.1:3000/sandboxes", timeout=10) as response:
        managed = [r for r in json.load(response) if r.get("metadata", {}).get("agentone.provider") == "agentone-single-node-p2"]
    assert not managed, managed
    remaining = subprocess.check_output(["docker", "ps", "-aq", "--filter", "label=agentone.provider=single-node-p1"], text=True).strip()
    assert not remaining
    check("both_backends_released_no_managed_residue")


if __name__ == "__main__":
    os.umask(0o077)
    try:
        main()
        RESULT["passed"] = True
    except Exception as error:
        RESULT["passed"] = False
        RESULT["error"] = str(error)
        raise
    finally:
        Path(os.environ.get("PROVIDER_ACCEPTANCE_OUTPUT", str(p1.ROOT / "evidence/p2/api-acceptance.json"))).write_text(json.dumps(RESULT, ensure_ascii=False, indent=2) + "\n")
