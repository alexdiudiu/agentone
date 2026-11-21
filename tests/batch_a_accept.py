#!/usr/bin/env python3
"""Batch A acceptance against a deployed cluster.

Covers the frozen user path from docs/cluster/AgentOne-产品目标与功能基线.md §9.3:

  * admin creates two developer owners and owner isolation holds;
  * configured agent v1 -> publish -> deploy -> session -> CSV upload -> 3 turns
    -> report/Artifact -> usage/execution evidence;
  * version switch keeps old sessions pinned and new sessions on v2;
  * BYO single-file Python agent completes the same CSV path;
  * endpoint token accepts authorized calls and rejects missing tokens;
  * a deliberately slow BYO turn is cancelled;
  * the same product path runs on container/microVM/VM.

Only the standard library is used.  Tokens are never written to the evidence
file or stdout.

Examples:
  AGENTONE_ADMIN_TOKEN=... ./tests/batch_a_accept.py --base-url http://172.16.3.14:30088
  AGENTONE_ADMIN_TOKEN=... ./tests/batch_a_accept.py --runtimes container,cube,vm
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

CSV = "name,amount\nA,10\nB,20\nC,30\n"
PREFLIGHT_SOURCE = """import csv, decimal, json, pathlib, sys, urllib.request

def execute(context, call):
    root = pathlib.Path(context.get('workspace', {}).get('path') or '/tmp/agentone-workspace')
    (root / 'probe.txt').write_text('ok', encoding='utf-8')
    return {
        'assistant_message': 'runtime probe ok',
        'result': {
            'python': sys.version.split()[0],
            'modules': ['csv', 'decimal', 'json', 'pathlib', 'urllib.request'],
            'workspace': str(root),
        },
        'workspace_commit': {'files': ['probe.txt']},
        'checkpoint': {},
    }
"""


class ApiError(RuntimeError):
    def __init__(self, status, body):
        super().__init__("HTTP %s: %s" % (status, body))
        self.status = status
        self.body = body


class Client:
    def __init__(self, base):
        self.base = base.rstrip("/")

    def request(self, method, path, body=None, token=None, timeout=120):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as response:
                raw = response.read(2 * 1024 * 1024)
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read(20000)
            try:
                payload = json.loads(raw)
            except Exception:
                payload = {"raw": raw.decode(errors="replace")}
            raise ApiError(exc.code, payload) from None

    def get(self, path, token=None, timeout=120):
        return self.request("GET", path, token=token, timeout=timeout)

    def post(self, path, body=None, token=None, timeout=120):
        return self.request("POST", path, body=body or {}, token=token,
                            timeout=timeout)

    def delete(self, path, token=None, timeout=120):
        return self.request("DELETE", path, token=token, timeout=timeout)

    def bytes(self, path, token=None):
        req = urllib.request.Request(self.base + path,
                                     headers={"Authorization": "Bearer " + token})
        with urllib.request.urlopen(req, timeout=120) as response:
            return response.read(2 * 1024 * 1024)


class Acceptance:
    def __init__(self, client, admin_token, runtimes, timeout, preflight_only=False):
        self.client = client
        self.admin = admin_token
        self.runtimes = runtimes
        self.timeout = timeout
        self.preflight_only = preflight_only
        self.steps = []
        self.created = {"users": [], "agents": []}

    def record(self, name, detail=None):
        print("PASS %s" % name, flush=True)
        self.steps.append({"name": name, "ok": True,
                           "detail": detail or {}, "at": self.now()})

    def fail(self, name, exc):
        self.steps.append({"name": name, "ok": False, "error": str(exc),
                           "at": self.now()})
        raise exc

    @staticmethod
    def now():
        return datetime.now(timezone.utc).isoformat()

    def user(self, prefix, role="user"):
        name = "%s-%s" % (prefix, uuid.uuid4().hex[:8])
        result = self.client.post("/api/admin/users",
                                  {"username": name, "role": role},
                                  token=self.admin)
        self.created["users"].append({"username": name, "id": result["id"]})
        return name, result["token"]

    def agent(self, token, name, runtime):
        result = self.client.post("/api/agents",
                                  {"name": name, "runtime_kind": runtime,
                                   "spec": {}}, token=token)
        self.created["agents"].append({"id": result["id"], "runtime": runtime,
                                       "name": name})
        return result["id"]

    def wait_turn(self, token, turn_id, timeout=None):
        deadline = time.time() + (timeout or self.timeout)
        last = None
        while time.time() < deadline:
            last = self.client.get("/api/turns/" + turn_id, token=token)
            if last.get("state") in ("SUCCEEDED", "FAILED", "CANCELLED"):
                return last
            time.sleep(3)
        raise TimeoutError("turn %s did not finish: %s" % (turn_id, last))

    def send(self, token, session_id, text, timeout=None):
        result = self.client.post("/api/sessions/%s/turns" % session_id,
                                  {"input": text}, token=token)
        return self.wait_turn(token, result["id"], timeout=timeout)

    def upload(self, token, session_id, name, text):
        encoded = base64.b64encode(text.encode()).decode()
        return self.client.post("/api/sessions/%s/files" % session_id,
                                {"name": name, "content_b64": encoded},
                                token=token)

    def download(self, token, session_id, name):
        return self.client.bytes(
            "/api/sessions/%s/files/%s" % (session_id, name), token=token)

    # ------------------------------------------------------------- workflows
    def probe_runtime(self, token, runtime):
        """Verify Python + stdlib + Workspace without calling the model."""
        agent = self.agent(token, "probe-%s" % runtime, runtime)
        self.client.post("/api/agents/%s/draft" % agent,
                         {"mode": "byo", "runtime_kind": runtime,
                          "source": PREFLIGHT_SOURCE}, token=token)
        version = self.client.post("/api/agents/%s/versions" % agent, {},
                                    token=token)
        publication = self.client.post(
            "/api/agents/%s/publications" % agent,
            {"version_id": version["id"]}, token=token)
        deployment = self.client.post(
            "/api/agents/%s/deployments" % agent,
            {"publication_id": publication["id"], "name": "probe-%s" % runtime},
            token=token)
        session = self.client.post(
            "/api/deployments/%s/sessions" % deployment["id"],
            {"title": "probe-%s" % runtime}, token=token)
        turn = self.send(token, session["id"], "runtime probe", timeout=self.timeout)
        if turn["state"] != "SUCCEEDED":
            raise RuntimeError("%s runtime probe failed: %s"
                               % (runtime, turn.get("error")))
        result = turn.get("result") or {}
        if not result.get("python"):
            raise RuntimeError("%s probe did not report Python" % runtime)
        files = self.client.get("/api/sessions/%s/files" % session["id"],
                                token=token)["items"]
        if not any(item["name"] == "probe.txt" for item in files):
            raise RuntimeError("%s probe workspace file missing" % runtime)
        return {"python": result.get("python"), "modules": result.get("modules")}

    def run(self):
        admin = self.client.get("/api/me", token=self.admin)
        if admin.get("role") != "admin":
            raise RuntimeError("admin token is not an admin account")

        dev_a, token_a = self.user("batch-a")
        dev_b, token_b = self.user("batch-b")
        self.record("admin-creates-two-developers")

        if self.preflight_only:
            for runtime in self.runtimes:
                probe = self.probe_runtime(token_a, runtime)
                self.record("probe-%s" % runtime, probe)
            return

        model = self.client.get("/api/model-status", token=self.admin)
        if not model.get("configured"):
            raise RuntimeError("model is not configured; create agentone-model first")
        self.record("admin-and-model", {"model": model.get("model")})

        agent_a = self.agent(token_a, "csv-configured", "container")
        self.client.post("/api/agents/%s/draft" % agent_a,
                         {"mode": "configured", "runtime_kind": "container",
                          "system_prompt": "You are a CSV analyst. Answer in concise "
                                           "Chinese. Use summarize_csv for exact facts "
                                           "when a CSV exists and write report.md."},
                         token=token_a)
        debug = self.client.post("/api/agents/%s/debug" % agent_a, {},
                                 token=token_a)
        debug_turn = self.send(token_a, debug["session_id"],
                               "请用一句话说明你可以处理什么文件。", timeout=300)
        if not (debug_turn.get("result") or {}).get("python"):
            raise RuntimeError("guest did not report a Python runtime")
        self.record("configured-debug", {"state": debug_turn["state"],
                                         "python": debug_turn["result"]["python"]})

        version1 = self.client.post("/api/agents/%s/versions" % agent_a, {},
                                    token=token_a)
        publication1 = self.client.post(
            "/api/agents/%s/publications" % agent_a,
            {"version_id": version1["id"]}, token=token_a)
        deployment = self.client.post(
            "/api/agents/%s/deployments" % agent_a,
            {"publication_id": publication1["id"], "name": "csv-service"},
            token=token_a)
        endpoint_token = deployment.pop("endpoint_token")
        self.record("v1-publish-and-deploy", {"deployment": deployment["id"]})

        session1 = self.client.post(
            "/api/deployments/%s/sessions" % deployment["id"],
            {"title": "acceptance-session-1"}, token=token_a)
        self.upload(token_a, session1["id"], "data.csv", CSV)
        states = []
        for text in ("请分析 data.csv 的行数和 amount 列合计。",
                     "amount 的最大值是多少？",
                     "请把结论写入 report.md 并给出简短中文说明。"):
            states.append(self.send(token_a, session1["id"], text)["state"])
        if any(state != "SUCCEEDED" for state in states):
            raise RuntimeError("configured turns failed: %s" % states)
        files = self.client.get("/api/sessions/%s/files" % session1["id"],
                                token=token_a)["items"]
        report = next((f for f in files if f["name"] == "report.md"), None)
        if not report or not report.get("artifact"):
            raise RuntimeError("report.md artifact missing: %s" % files)
        report_text = self.download(token_a, session1["id"], "report.md").decode(
            errors="replace")
        if not report_text.strip():
            raise RuntimeError("report.md is empty")
        versions = self.client.get(
            "/api/sessions/%s/files/report.md/versions" % session1["id"],
            token=token_a)["items"]
        if not versions:
            raise RuntimeError("report.md has no version history")
        oldest = versions[-1]["version"]
        version_text = self.client.bytes(
            "/api/sessions/%s/files/report.md/versions/%s"
            % (session1["id"], oldest), token=token_a).decode(errors="replace")
        if not version_text.strip():
            raise RuntimeError("workspace version download is empty")
        usage = self.client.get("/api/usage", token=token_a)
        if usage.get("totals", {}).get("turn", 0) < 3:
            raise RuntimeError("usage did not record turns: %s" % usage)
        self.record("configured-three-turns-and-report",
                    {"files": [f["name"] for f in files],
                     "report_versions": len(versions),
                     "usage": usage.get("totals")})

        # Execution evidence: the last turn exposes its job/runtime/version.
        last_turn = self.client.get(
            "/api/sessions/%s/turns" % session1["id"], token=token_a)["items"][-1]
        evidence = self.client.get("/api/turns/" + last_turn["id"], token=token_a)
        execution = evidence.get("execution") or {}
        if execution.get("version_id") != version1["id"]:
            raise RuntimeError("execution is not traceable to v1: %s" % execution)
        if not (evidence.get("result") or {}).get("python"):
            raise RuntimeError("configured turn did not report a Python runtime")
        self.record("execution-evidence", {"job": execution.get("job_id"),
                                           "runtime": execution.get("runtime_kind"),
                                           "python": evidence["result"]["python"]})

        # Version 2 is explicitly switched, old session stays on v1.
        self.client.post("/api/agents/%s/draft" % agent_a,
                         {"mode": "configured", "runtime_kind": "container",
                          "system_prompt": "You are a CSV analyst v2. Use "
                                           "summarize_csv and write report.md."},
                         token=token_a)
        version2 = self.client.post("/api/agents/%s/versions" % agent_a, {},
                                    token=token_a)
        publication2 = self.client.post(
            "/api/agents/%s/publications" % agent_a,
            {"version_id": version2["id"]}, token=token_a)
        self.client.post("/api/deployments/%s" % deployment["id"],
                         {"action": "switch",
                          "publication_id": publication2["id"]}, token=token_a)
        session2 = self.client.post(
            "/api/deployments/%s/sessions" % deployment["id"],
            {"title": "acceptance-session-2"}, token=token_a)
        pinned = self.client.get("/api/sessions/%s" % session1["id"],
                                 token=token_a)
        if pinned["version_id"] != version1["id"]:
            raise RuntimeError("old session moved to another version")
        if session2["version_id"] != version2["id"]:
            raise RuntimeError("new session did not use v2")
        self.record("version-switch-pins-old-session")

        # Owner isolation: developer B cannot open developer A's agent.
        try:
            self.client.get("/api/agents/%s" % agent_a, token=token_b)
            raise RuntimeError("cross-owner agent read succeeded")
        except ApiError as exc:
            if exc.status != 404:
                raise
        b_sessions = self.client.get("/api/sessions", token=token_b)["items"]
        if any(item["id"] == session1["id"] for item in b_sessions):
            raise RuntimeError("cross-owner session leaked")
        try:
            self.client.get("/api/sessions/%s" % session1["id"], token=self.admin)
            raise RuntimeError("admin read another owner's session content")
        except ApiError as exc:
            if exc.status != 404:
                raise
        self.record("owner-isolation")

        # Basic quota: the 21st immutable version is refused (limit is 20).
        quota_agent = self.agent(token_a, "quota-probe", "container")
        self.client.post("/api/agents/%s/draft" % quota_agent,
                         {"mode": "configured", "runtime_kind": "container",
                          "system_prompt": "quota probe"}, token=token_a)
        for _ in range(20):
            self.client.post("/api/agents/%s/versions" % quota_agent, {},
                             token=token_a)
        try:
            self.client.post("/api/agents/%s/versions" % quota_agent, {},
                             token=token_a)
            raise RuntimeError("version quota did not reject the 21st version")
        except ApiError as exc:
            if exc.status != 429:
                raise
        self.record("quota-rejection")

        # Endpoint token: required, and works for the owning deployment.
        try:
            self.client.get("/v1/endpoints/%s/sessions/%s"
                            % (deployment["id"], session1["id"]))
            raise RuntimeError("endpoint accepted a missing token")
        except ApiError as exc:
            if exc.status != 401:
                raise
        try:
            self.client.get("/v1/endpoints/%s/sessions/%s"
                            % (deployment["id"], session1["id"]), token=token_a)
            raise RuntimeError("endpoint accepted a user token as endpoint token")
        except ApiError as exc:
            if exc.status != 401:
                raise
        endpoint_view = self.client.get(
            "/v1/endpoints/%s/sessions/%s" % (deployment["id"], session1["id"]),
            token=endpoint_token)
        if endpoint_view["session"]["id"] != session1["id"]:
            raise RuntimeError("endpoint returned the wrong session")
        self.record("endpoint-auth")

        # BYO owns the loop and processes the same CSV.
        agent_b = self.agent(token_b, "csv-byo", "container")
        sample = self.client.get("/api/product-sample", token=token_b)["source"]
        self.client.post("/api/agents/%s/draft" % agent_b,
                         {"mode": "byo", "runtime_kind": "container",
                          "source": sample}, token=token_b)
        byo_version = self.client.post("/api/agents/%s/versions" % agent_b, {},
                                       token=token_b)
        byo_pub = self.client.post("/api/agents/%s/publications" % agent_b,
                                   {"version_id": byo_version["id"]},
                                   token=token_b)
        byo_dep = self.client.post("/api/agents/%s/deployments" % agent_b,
                                   {"publication_id": byo_pub["id"],
                                    "name": "byo-service"}, token=token_b)
        byo_session = self.client.post(
            "/api/deployments/%s/sessions" % byo_dep["id"],
            {"title": "byo-session"}, token=token_b)
        self.upload(token_b, byo_session["id"], "data.csv", CSV)
        byo_turn = self.send(token_b, byo_session["id"],
                             "请按 BYO 逻辑分析 CSV 并写出 report.md。")
        if byo_turn["state"] != "SUCCEEDED":
            raise RuntimeError("BYO turn failed: %s" % byo_turn.get("error"))
        if not (byo_turn.get("result") or {}).get("python"):
            raise RuntimeError("BYO turn did not report a Python runtime")
        byo_files = self.client.get("/api/sessions/%s/files" % byo_session["id"],
                                    token=token_b)["items"]
        if not any(f["name"] == "report.md" and f["artifact"]
                   for f in byo_files):
            raise RuntimeError("BYO report.md missing: %s" % byo_files)
        self.record("byo-csv-path", {"version": byo_version["seq"]})

        # Cancellation uses a BYO agent that sleeps, so the turn is running
        # when cancel arrives rather than racing a fast model response.
        agent_c = self.agent(token_a, "cancel-probe", "container")
        slow = ("import time\n"
                "def execute(context, call):\n"
                "    time.sleep(120)\n"
                "    return {'assistant_message': 'done'}\n")
        self.client.post("/api/agents/%s/draft" % agent_c,
                         {"mode": "byo", "runtime_kind": "container",
                          "source": slow}, token=token_a)
        cancel_version = self.client.post("/api/agents/%s/versions" % agent_c,
                                          {}, token=token_a)
        cancel_pub = self.client.post("/api/agents/%s/publications" % agent_c,
                                      {"version_id": cancel_version["id"]},
                                      token=token_a)
        cancel_dep = self.client.post("/api/agents/%s/deployments" % agent_c,
                                      {"publication_id": cancel_pub["id"],
                                       "name": "cancel-service"}, token=token_a)
        cancel_session = self.client.post(
            "/api/deployments/%s/sessions" % cancel_dep["id"],
            {"title": "cancel-session"}, token=token_a)
        started = self.client.post(
            "/api/sessions/%s/turns" % cancel_session["id"],
            {"input": "start the slow turn"}, token=token_a)
        time.sleep(5)
        self.client.post("/api/turns/%s/cancel" % started["id"], {},
                         token=token_a)
        cancelled = self.wait_turn(token_a, started["id"], timeout=120)
        if cancelled["state"] != "CANCELLED":
            raise RuntimeError("turn was not cancelled: %s" % cancelled)
        self.record("cancel-running-turn")

        # Three-runtime compatibility: one simple configured turn per runtime.
        for runtime in self.runtimes:
            probe = self.probe_runtime(token_a, runtime)
            agent = self.agent(token_a, "runtime-%s" % runtime, runtime)
            self.client.post("/api/agents/%s/draft" % agent,
                             {"mode": "configured", "runtime_kind": runtime,
                              "system_prompt": "Answer in one short Chinese sentence."},
                             token=token_a)
            version = self.client.post("/api/agents/%s/versions" % agent, {},
                                       token=token_a)
            publication = self.client.post(
                "/api/agents/%s/publications" % agent,
                {"version_id": version["id"]}, token=token_a)
            dep = self.client.post("/api/agents/%s/deployments" % agent,
                                   {"publication_id": publication["id"],
                                    "name": "runtime-%s" % runtime},
                                   token=token_a)
            session = self.client.post(
                "/api/deployments/%s/sessions" % dep["id"],
                {"title": "runtime-%s" % runtime}, token=token_a)
            turn = self.send(token_a, session["id"],
                             "请用一句话说明当前运行时。", timeout=self.timeout)
            if turn["state"] != "SUCCEEDED":
                raise RuntimeError("%s turn failed: %s"
                                   % (runtime, turn.get("error")))
            python_version = (turn.get("result") or {}).get("python")
            if not python_version:
                raise RuntimeError("%s guest did not report Python" % runtime)
            self.record("runtime-%s" % runtime,
                        {"version": version["seq"], "python": python_version,
                         "probe": probe})

    def summary(self):
        return {
            "started": self.now(),
            "base_url": self.client.base,
            "ok": True,
            "steps": self.steps,
            "created": self.created,
        }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.environ.get(
        "AGENTONE_BASE_URL", "http://172.16.3.14:30088"))
    parser.add_argument("--admin-token-file", default=os.environ.get(
        "AGENTONE_ADMIN_TOKEN_FILE", ""))
    parser.add_argument("--runtimes", default="container,cube,vm",
                        help="comma list; use 'container' for a short run")
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--preflight-only", action="store_true",
                        help="only verify Python/stdlib/Workspace per runtime; no model needed")
    parser.add_argument("--evidence", default="")
    args = parser.parse_args(argv)

    token = os.environ.get("AGENTONE_ADMIN_TOKEN", "")
    if not token and args.admin_token_file:
        token = Path(args.admin_token_file).read_text().strip()
    if not token:
        print("set AGENTONE_ADMIN_TOKEN or --admin-token-file", file=sys.stderr)
        return 2
    runtimes = [item.strip() for item in args.runtimes.split(",") if item.strip()]
    bad = [item for item in runtimes if item not in ("container", "cube", "vm")]
    if bad:
        print("unknown runtime(s): %s" % ",".join(bad), file=sys.stderr)
        return 2

    acceptance = Acceptance(Client(args.base_url), token, runtimes, args.timeout,
                            preflight_only=args.preflight_only)
    try:
        acceptance.run()
    except Exception as exc:
        acceptance.steps.append({"name": "FAILED", "ok": False,
                                 "error": str(exc), "at": acceptance.now()})
        print("FAIL %s" % exc, file=sys.stderr)
        result = acceptance.summary()
        result["ok"] = False
    else:
        result = acceptance.summary()

    text = json.dumps(result, indent=2, ensure_ascii=False)
    if args.evidence:
        path = Path(args.evidence)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n")
        print("evidence: %s" % path)
    print(text)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
