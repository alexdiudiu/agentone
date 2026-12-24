#!/usr/bin/env python3
"""Isolated two-runner acceptance for Container pool runner identity binding.

Run only with LEDGER_DSN pointing at a dedicated *_test database.  The script
starts a minimal real HTTP API handler over the isolated ledger, registers two
synthetic runners, and checks positive and adversarial request sequences.
Output contains only redacted runner labels and response conclusions.
"""
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from agentone import config, container_pool
from agentone.api import Handler
from provider.task_ledger import Ledger, ensure_test_database

DSN = os.environ.get("LEDGER_DSN")
if not DSN:
    print("LEDGER_DSN must point at a dedicated *_test database", file=sys.stderr)
    sys.exit(2)


class Store:
    @staticmethod
    def user_by_token(token):
        return None


def main():
    db = Ledger(DSN)
    ensure_test_database(db.current_database())
    db.init_schema(reset=True)
    pool = container_pool.ContainerPool(db)
    pool.init()
    with db._tx(privileged=True) as con:
        con.run("DELETE FROM container_pool_entries")
        con.run("DELETE FROM pool_targets")
    Handler.ledger = db
    Handler.pool = pool
    Handler.store = Store()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]

    config.CONTAINER_POOL_TOKEN = "isolated-shared-token"
    config.WORKLOAD_KEY = "isolated-workload-key"
    config.WORKLOAD_TOKEN_TTL = 900
    config.DATA_API_URL = "http://api.invalid"
    config.TASK_TIMEOUT_SECONDS = 60
    shared = config.CONTAINER_POOL_TOKEN

    def call(method, path, body=None, token=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(base + path, data=data,
                                     method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw) if raw else {}
            except ValueError:
                return exc.code, {}

    def check(label, ok, runner=None, **detail):
        row = {"check": label, "passed": bool(ok)}
        if runner:
            row["runner"] = runner
        row.update(detail)
        print(json.dumps(row, ensure_ascii=False), flush=True)
        if not ok:
            raise RuntimeError(label)

    def job(agent):
        job_id = db.enqueue("agent_turn", {
            "kind": "agent_turn", "agent_id": agent,
            "runtime_kind": "container", "turn_id": "turn-" + agent},
            tenant="u1")
        claimed = db.claim("worker-isolation", lease_seconds=60, job_id=job_id)
        db.start(job_id, "worker-isolation", claimed["fence_token"])
        return job_id, claimed["fence_token"]

    try:
        # Bootstrap two synthetic runners; only redacted labels are reported.
        st_a, reg_a = call("POST", "/api/runtime/pool/register",
                           {"pod_name": "pool-isolated-a", "pod_ip": "",
                            "profile": "default"}, token=shared)
        token_a = reg_a.get("runner_token") or ""
        check("runner A registers with its own identity",
              st_a == 200 and bool(token_a), runner="A", status=st_a,
              pod="pool-isolated-a")
        job_a, fence_a = job("agent-a")
        assigned_a = pool.assign(job_a, "worker-isolation", fence_a)
        st_b, reg_b = call("POST", "/api/runtime/pool/register",
                           {"pod_name": "pool-isolated-b", "pod_ip": "",
                            "profile": "default"}, token=shared)
        token_b = reg_b.get("runner_token") or ""
        check("runner B registers with its own identity",
              st_b == 200 and bool(token_b) and token_b != token_a,
              runner="B", status=st_b, pod="pool-isolated-b")
        job_b, fence_b = job("agent-b")
        assigned_b = pool.assign(job_b, "worker-isolation", fence_b)
        check("worker assigns one independent job per pool pod",
              bool(assigned_a) and bool(assigned_b)
              and assigned_a["pod"] == "pool-isolated-a"
              and assigned_b["pod"] == "pool-isolated-b",
              pods=[assigned_a and assigned_a["pod"],
                    assigned_b and assigned_b["pod"]])

        st, body_a = call("GET", "/api/runtime/pool/assignment", token=token_a)
        check("runner A reads its own assignment",
              st == 200 and body_a.get("job_id") == job_a, runner="A", status=st)
        st, body_b = call("GET", "/api/runtime/pool/assignment?pod=pool-isolated-b",
                          token=token_b)
        check("runner B reads its own assignment",
              st == 200 and body_b.get("job_id") == job_b, runner="B", status=st)
        st, cred_a = call("GET", "/api/runtime/pool/credential?pod=pool-isolated-a&job="
                          + job_a, token=token_a)
        check("runner A obtains its own current-fence credential",
              st == 200 and cred_a.get("job_id") == job_a
              and cred_a.get("fence") == fence_a, runner="A", status=st)
        st, cred_b = call("GET", "/api/runtime/pool/credential?pod=pool-isolated-b&job="
                          + job_b, token=token_b)
        check("runner B obtains its own current-fence credential",
              st == 200 and cred_b.get("job_id") == job_b
              and cred_b.get("fence") == fence_b, runner="B", status=st)

        with db._tx() as con:
            before_b = con.run(
                """SELECT state,job_id,updated_at,runner_token_hash
                     FROM container_pool_entries
                    WHERE pod_name='pool-isolated-b'""")[0]
        ledger_b_before = db.get(job_b)

        # Adversarial requests from A against B and with shared token only.
        rejected = []
        for label, method, path, body, token in (
                ("A reads B assignment by pod name", "GET",
                 "/api/runtime/pool/assignment?pod=pool-isolated-b", None, token_a),
                ("shared token reads B assignment", "GET",
                 "/api/runtime/pool/assignment?pod=pool-isolated-b", None, shared),
                ("A requests B credential", "GET",
                 "/api/runtime/pool/credential?pod=pool-isolated-b&job=" + job_b,
                 None, token_a),
                ("shared token requests B credential", "GET",
                 "/api/runtime/pool/credential?pod=pool-isolated-b&job=" + job_b,
                 None, shared),
                ("A mixes own pod with B job credential", "GET",
                 "/api/runtime/pool/credential?pod=pool-isolated-a&job=" + job_b,
                 None, token_a),
                ("A completes B job", "POST", "/api/runtime/pool/done",
                 {"pod_name": "pool-isolated-b", "job_id": job_b}, token_a),
                ("shared token completes B job", "POST", "/api/runtime/pool/done",
                 {"pod_name": "pool-isolated-b", "job_id": job_b}, shared),
                ("A overwrites B registration", "POST",
                 "/api/runtime/pool/register",
                 {"pod_name": "pool-isolated-b", "pod_ip": "", "profile": "default"},
                 token_a),
                ("shared token overwrites B registration", "POST",
                 "/api/runtime/pool/register",
                 {"pod_name": "pool-isolated-b", "pod_ip": "", "profile": "default"},
                 shared)):
            code, payload = call(method, path, body, token=token)
            leaked = token_a and token_a in json.dumps(payload) or (
                token_b and token_b in json.dumps(payload))
            rejected.append({"request": label, "status": code,
                             "rejected": code == 403 and not leaked})
            check(label + " rejected", code == 403 and not leaked,
                  runner="A", status=code)
        check("all adversarial requests rejected with 403",
              all(item["rejected"] for item in rejected),
              responses=[{"request": item["request"], "status": item["status"]}
                         for item in rejected])

        with db._tx() as con:
            after_b = con.run(
                """SELECT state,job_id,updated_at,runner_token_hash
                     FROM container_pool_entries
                    WHERE pod_name='pool-isolated-b'""")[0]
        ledger_b_after = db.get(job_b)
        check("B entry and ledger unchanged after A rejections",
              after_b == before_b
              and ledger_b_after["state"] == ledger_b_before["state"]
              and ledger_b_after["runtime_ref"] == ledger_b_before["runtime_ref"]
              and ledger_b_after["owner"] == ledger_b_before["owner"]
              and ledger_b_after["fence_token"] == ledger_b_before["fence_token"],
              runner="B", entry_state=after_b[0], job_state=ledger_b_after["state"])
        st, still_b = call("GET", "/api/runtime/pool/assignment",
                           token=token_b)
        check("B can still read its assignment after A rejections",
              st == 200 and still_b.get("job_id") == job_b, runner="B", status=st)
        st, cred_b2 = call("GET", "/api/runtime/pool/credential?pod=pool-isolated-b&job="
                           + job_b, token=token_b)
        check("B can still obtain its credential after A rejections",
              st == 200 and cred_b2.get("job_id") == job_b, runner="B", status=st)

        # Both runners independently finish their own tasks.
        st, done_a = call("POST", "/api/runtime/pool/done",
                          {"pod_name": "pool-isolated-a", "job_id": job_a},
                          token=token_a)
        check("runner A completes its own task",
              st == 200 and done_a.get("state") == "READY", runner="A", status=st)
        st, done_b = call("POST", "/api/runtime/pool/done",
                          {"pod_name": "pool-isolated-b", "job_id": job_b},
                          token=token_b)
        check("runner B completes its own task",
              st == 200 and done_b.get("state") == "READY", runner="B", status=st)
        st, re_a = call("POST", "/api/runtime/pool/register",
                        {"pod_name": "pool-isolated-a", "pod_ip": "",
                         "profile": "default"}, token=token_a)
        st_b2, re_b = call("POST", "/api/runtime/pool/register",
                           {"pod_name": "pool-isolated-b", "pod_ip": "",
                            "profile": "default"}, token=token_b)
        check("both runners refresh READY with their persisted identity",
              st == 200 and st_b2 == 200
              and re_a.get("runner_id") == reg_a.get("runner_id")
              and re_b.get("runner_id") == reg_b.get("runner_id")
              and "runner_token" not in re_a and "runner_token" not in re_b,
              statuses=[st, st_b2])
        with db._tx() as con:
            states = dict(con.run("SELECT pod_name,state FROM container_pool_entries"))
            refs = dict(con.run("SELECT id,runtime_ref FROM ledger_jobs"))
        check("entries READY and ledger runtime ownership preserved",
              states == {"pool-isolated-a": "READY", "pool-isolated-b": "READY"}
              and refs == {job_a: "pool-isolated-a", job_b: "pool-isolated-b"},
              entries=states)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


if __name__ == "__main__":
    main()
