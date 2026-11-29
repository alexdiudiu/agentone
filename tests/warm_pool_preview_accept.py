"""Explicit preview-only, two-owner single-use pool acceptance.

Run inside the preview API pod after enabling a one-slot pool. Creates only
synthetic owners and uses normal product APIs. Prints resource IDs, no tokens.
"""
import concurrent.futures
import json
import secrets
import time
import urllib.request
import uuid

from agentone import config
from agentone.store import PlatformStore
from provider.task_ledger import Ledger

ledger = Ledger(config.DB_DSN)
assert ledger.current_database() == "agentone_preview"
assert config.CUBE_WARM_POOL_TARGET == 1
marker = "/tmp/pool-isolation-" + uuid.uuid4().hex
source = ("def execute(context, call):\n"
          "    import os\n"
          "    marker = " + repr(marker) + "\n"
          "    assert not os.path.exists(marker), 'private guest reused'\n"
          "    open(marker, 'w').write('synthetic private marker')\n"
          "    return {'assistant_message':'isolated', 'result':{'isolated':True}, "
          "'workspace_commit':{'files':[]}, 'checkpoint':{}}\n")


def request(token, method, path, body=None):
    req = urllib.request.Request("http://127.0.0.1:8080" + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as response:
        return json.load(response)


def fixture():
    token = secrets.token_urlsafe(32)
    owner = PlatformStore(ledger).create_user("pool-probe-" + uuid.uuid4().hex[:10], token)
    agent = request(token, "POST", "/api/agents", {
        "name": "Pool isolation probe", "runtime_kind": "cube", "spec": {}})["id"]
    request(token, "POST", "/api/agents/" + agent + "/draft", {
        "mode": "byo", "runtime_kind": "cube", "source": source})
    version = request(token, "POST", "/api/agents/" + agent + "/versions", {})
    publication = request(token, "POST", "/api/agents/" + agent + "/publications", {"version_id": version["id"]})
    deployment = request(token, "POST", "/api/agents/" + agent + "/deployments", {
        "publication_id": publication["id"], "name": "Pool isolation probe"})
    session = request(token, "POST", "/api/deployments/" + deployment["id"] + "/sessions", {})
    return token, owner, session["id"]


def await_ready():
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        with ledger._tx() as con:
            ready = con.run("SELECT count(*) FROM runtime_pool_entries WHERE state='READY' AND expires_at>now()")[0][0]
        if ready == 1:
            return
        time.sleep(.5)
    raise RuntimeError("pool did not become ready")


def turn(f):
    token, owner, session = f
    started = time.monotonic()
    item = request(token, "POST", "/api/sessions/" + session + "/turns", {"input": "isolation probe"})
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        state = request(token, "GET", "/api/turns/" + item["id"])
        if state["state"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
            break
        time.sleep(.2)
    assert state["state"] == "SUCCEEDED", state.get("error")
    assert state["result"]["isolated"] is True
    elapsed = (time.monotonic() - started) * 1000
    job_id = state["execution"]["job_id"]
    while time.monotonic() < deadline:
        job = ledger.get(job_id)
        if job["release_state"] == "RELEASED":
            break
        time.sleep(.2)
    assert job["release_state"] == "RELEASED"
    events = request(token, "GET", "/api/tasks/" + job_id + "/events")["items"]
    created = next(e for e in events if e["stage"] == "runtime_created")
    return {"owner": owner, "job_id": job_id, "ref": job["runtime_ref"],
            "pool_hit": created["detail"]["pool_hit"], "terminal_ms": elapsed,
            "release_state": job["release_state"], "events": events}


fixtures = [fixture(), fixture()]
await_ready()
with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
    results = list(executor.map(turn, fixtures))
assert any(r["pool_hit"] for r in results)
await_ready()
results.append(turn(fixtures[0]))
assert results[-1]["pool_hit"]
assert len({r["ref"] for r in results}) == 3
print(json.dumps({"ok": True, "single_use_and_cross_owner_isolation": True, "samples": results}))
