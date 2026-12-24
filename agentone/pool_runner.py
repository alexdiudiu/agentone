"""Container warm-pool runner (runs inside an agentone-pool pod).

Registers as READY, polls for one assignment at a time, runs the bootstrap in a
subprocess with credentials supplied only in that response, wipes the
workspace and reports done. The pod is reused; no customer data is retained.
"""
import base64
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .container_pool import RECOVERY_TOKEN_FILE

API = os.environ.get("AGENTONE_API_URL", "").rstrip("/")
TOKEN = os.environ.get("AGENTONE_POOL_TOKEN", "").strip()
POD = os.environ.get("POD_NAME") or os.uname().nodename
IDENTITY_FILE = (os.environ.get("AGENTONE_POOL_IDENTITY_FILE")
                 or "/var/lib/agentone-pool/runner-identity.json")
WORKSPACE = "/tmp/agentone-workspace"
RECOVERY_DIR = os.path.dirname(RECOVERY_TOKEN_FILE)
RUNNER_TOKEN = None
RUNNER_ID = None
# Only these inherited variables reach the task; the pool token and API URL
# stay in the runner process.
BASE_ENV = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "TZ",
            "SSL_CERT_FILE", "SSL_CERT_DIR")


def task_env(extra):
    env = {key: os.environ[key] for key in BASE_ENV if key in os.environ}
    env.update(extra or {})
    return env


def request(method, path, body=None, token=None):
    credential = token if token is not None else (RUNNER_TOKEN or TOKEN)
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path, data=data, method=method,
        headers={"Authorization": "Bearer " + credential,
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


def _load_identity():
    global RUNNER_TOKEN, RUNNER_ID
    try:
        with open(IDENTITY_FILE, encoding="utf-8") as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return False
    token = value.get("runner_token") if isinstance(value, dict) else None
    if (not isinstance(token, str) or not token
            or value.get("pod") != POD):
        return False
    RUNNER_TOKEN = token
    RUNNER_ID = value.get("runner_id")
    return True


def _save_identity(token, runner_id):
    try:
        directory = os.path.dirname(IDENTITY_FILE) or "."
        os.makedirs(directory, mode=0o700, exist_ok=True)
        tmp = IDENTITY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump({"runner_id": runner_id, "runner_token": token,
                       "pod": POD}, handle)
        os.chmod(tmp, 0o600)
        os.replace(tmp, IDENTITY_FILE)
    except OSError as exc:
        # The in-memory identity still works for this container instance.
        print("pool runner identity persistence unavailable: %s" % exc,
              flush=True)


def _clear_identity():
    global RUNNER_TOKEN, RUNNER_ID
    RUNNER_TOKEN = None
    RUNNER_ID = None
    try:
        os.unlink(IDENTITY_FILE)
    except OSError:
        pass


def register():
    global RUNNER_TOKEN, RUNNER_ID
    profile = os.environ.get("AGENTONE_POOL_PROFILE") or "default"
    while True:
        if RUNNER_TOKEN:
            status, body = request(
                "POST", "/api/runtime/pool/register",
                {"pod_name": POD, "pod_ip": "", "profile": profile},
                token=RUNNER_TOKEN)
            if status == 200:
                RUNNER_ID = body.get("runner_id") or RUNNER_ID
                _save_identity(RUNNER_TOKEN, RUNNER_ID)
                return True
            if status == 409:
                # Already claimed after a restart: keep polling for assignment.
                return True
            if status in (401, 403):
                # The entry was removed by platform cleanup; bootstrap a fresh
                # identity only if the shared token is still accepted.
                _clear_identity()
            else:
                time.sleep(2)
                continue
        status, body = request(
            "POST", "/api/runtime/pool/register",
            {"pod_name": POD, "pod_ip": "", "profile": profile},
            token=TOKEN)
        if status == 200:
            token = body.get("runner_token")
            runner_id = body.get("runner_id")
            if isinstance(token, str) and token:
                RUNNER_TOKEN = token
                RUNNER_ID = runner_id
                _save_identity(token, runner_id)
            return True
        if status == 403:
            print("pool runner identity rejected", flush=True)
            return False
        if status == 409:
            return True
        time.sleep(2)


def _token_fence(token):
    """Read the signed token's fence claim (hint only; the API verifies it)."""
    try:
        raw = str(token or "").split(".", 1)[0]
        payload = json.loads(base64.urlsafe_b64decode(
            raw + "=" * (-len(raw) % 4)))
        return payload.get("fence")
    except Exception:
        return None


def _write_recovery(token):
    os.makedirs(RECOVERY_DIR, mode=0o700, exist_ok=True)
    tmp = RECOVERY_TOKEN_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(token)
    os.chmod(tmp, 0o600)
    os.replace(tmp, RECOVERY_TOKEN_FILE)


def _recovery_monitor(job_id, initial_fence, stop):
    """Poll the platform for the current-fence credential while a task runs.

    The pool runner holds only the technical pool token; the child guest sees
    only the private token file.  Credentials are written only for this pod's
    active assignment and only when the ledger fence advances.
    """
    fence = initial_fence
    last_token = None
    query = {"pod": POD, "job": job_id}
    if fence is not None:
        query["fence"] = str(fence)
    while not stop.wait(1):
        try:
            status, body = request(
                "GET", "/api/runtime/pool/credential?" + urllib.parse.urlencode(query),
                token=RUNNER_TOKEN)
        except Exception:
            continue
        if status == 409:
            # Suspension windows (lease expiry / recovery) are transient here;
            # keep polling so a replacement credential is still delivered.
            continue
        if status == 200 and body.get("token"):
            token = body["token"]
            fence = body.get("fence", fence)
            query["fence"] = str(fence) if fence is not None else ""
            if token != last_token:
                try:
                    _write_recovery(token)
                    last_token = token
                except OSError as exc:
                    print("pool recovery write failed: %s" % exc, flush=True)


def run_once(assignment):
    job_id = assignment.get("job_id")
    env = task_env(assignment.get("env"))
    if env.get("AGENTONE_DATA_TOKEN") and job_id:
        env.setdefault("AGENTONE_RECOVERY_TOKEN_FILE", RECOVERY_TOKEN_FILE)
    shutil.rmtree(RECOVERY_DIR, ignore_errors=True)
    os.makedirs(RECOVERY_DIR, mode=0o700, exist_ok=True)
    stop = threading.Event()
    monitor = None
    if env.get("AGENTONE_RECOVERY_TOKEN_FILE") and job_id:
        monitor = threading.Thread(
            target=_recovery_monitor,
            args=(job_id, _token_fence(env.get("AGENTONE_DATA_TOKEN")), stop),
            daemon=True)
        monitor.start()
    try:
        process = subprocess.Popen(assignment["command"], shell=True, env=env,
                                   cwd="/tmp")
        try:
            process.wait(timeout=int(assignment.get("timeout") or 1800))
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
    except Exception as exc:
        print("pool task failed: %s" % exc, flush=True)
    finally:
        stop.set()
        if monitor is not None:
            monitor.join(timeout=5)
        shutil.rmtree(WORKSPACE, ignore_errors=True)
        shutil.rmtree(RECOVERY_DIR, ignore_errors=True)


def main():
    if not API or not TOKEN:
        print("AGENTONE_API_URL and AGENTONE_POOL_TOKEN are required", flush=True)
        return 2
    _load_identity()
    if not register():
        return 2
    while True:
        # Identity is taken from the per-runner token, not a caller-supplied pod.
        status, body = request("GET", "/api/runtime/pool/assignment",
                               token=RUNNER_TOKEN)
        if status == 204:
            # Refresh READY expiry while idle so the entry never goes stale.
            register()
            time.sleep(0.2)
            continue
        if status == 409 and body.get("retire"):
            return 0
        if status in (401, 403):
            print("pool runner identity rejected", flush=True)
            return 2
        if status != 200:
            time.sleep(0.5)
            continue
        job_id = body["job_id"]
        run_once(body)
        request("POST", "/api/runtime/pool/done",
                {"pod_name": POD, "job_id": job_id},
                token=RUNNER_TOKEN)
        # Single use: the container instance exits and the Deployment starts a
        # fresh one. The pod object may be reused, but its writable layer,
        # processes and temp files are discarded with the container; the
        # identity file survives in its private emptyDir volume.
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
