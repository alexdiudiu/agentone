"""Container warm-pool runner (runs inside an agentone-pool pod).

Registers as READY, polls for one assignment at a time, runs the bootstrap in a
subprocess with credentials supplied only in that response, wipes the
workspace and reports done. The pod is reused; no customer data is retained.
"""
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request

API = os.environ.get("AGENTONE_API_URL", "").rstrip("/")
TOKEN = os.environ.get("AGENTONE_POOL_TOKEN", "").strip()
POD = os.environ.get("POD_NAME") or os.uname().nodename
WORKSPACE = "/tmp/agentone-workspace"


def request(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Authorization": "Bearer " + TOKEN,
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read() or b"{}")
        except ValueError:
            return exc.code, {}
    except Exception:
        return 0, {}


def register():
    while True:
        status, body = request("POST", "/api/runtime/pool/register",
                               {"pod_name": POD, "pod_ip": ""})
        if status == 200:
            return True
        if status == 403:
            print("pool token rejected", flush=True)
            return False
        # Already claimed after a restart: keep polling for the assignment.
        if status == 409:
            return True
        time.sleep(2)


def run_once(assignment):
    env = dict(os.environ)
    env.update(assignment.get("env") or {})
    try:
        subprocess.run(assignment["command"], shell=True, env=env,
                       timeout=int(assignment.get("timeout") or 1800),
                       cwd="/tmp")
    except Exception as exc:
        print("pool task failed: %s" % exc, flush=True)
    finally:
        shutil.rmtree(WORKSPACE, ignore_errors=True)


def main():
    if not API or not TOKEN:
        print("AGENTONE_API_URL and AGENTONE_POOL_TOKEN are required", flush=True)
        return 2
    if not register():
        return 2
    while True:
        status, body = request("GET", "/api/runtime/pool/assignment?pod=" + POD)
        if status == 204:
            # Refresh READY expiry while idle so the entry never goes stale.
            register()
            time.sleep(0.2)
            continue
        if status == 409 and body.get("retire"):
            return 0
        if status != 200:
            time.sleep(0.5)
            continue
        job_id = body["job_id"]
        run_once(body)
        request("POST", "/api/runtime/pool/done",
                {"pod_name": POD, "job_id": job_id})


if __name__ == "__main__":
    raise SystemExit(main())
