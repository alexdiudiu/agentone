"""Worker and reconciler for the Phase 1 platform."""
import json
import logging
import os
import threading
import time
import uuid

from provider.task_ledger import (
    Ledger, LeaseExpired, StaleFence, InvalidState, LedgerError,
    SUCCEEDED, FAILED, CANCELLED,
)

from . import config, workload_token
from .product import ProductStore
from .runtime import get_runtime, vpc_mac
from .store import PlatformStore
from .vpc import VpcLedger

log = logging.getLogger("agentone.worker")

ATTEMPTED_STATES = ("PENDING", "UNKNOWN", "CONFIRMED")


def payload_of(job):
    value = job.get("payload")
    if isinstance(value, (bytes, bytearray)):
        value = value.decode()
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {}
    return value or {}


def request_hash(payload):
    from provider.task_ledger import _canonical, _hash

    return _hash(_canonical(payload))


def runtime_kind_of(job):
    return job.get("runtime_kind") or payload_of(job).get("runtime_kind") or "container"


def _release(ledger, adapter, job_id, ref):
    if not ref:
        return
    try:
        adapter.delete(ref)
    except Exception as exc:
        try:
            ledger.release_failed(job_id, str(exc))
        except LedgerError:
            pass
        return
    try:
        ledger.release_succeeded(job_id, runtime_ref=ref)
    except LedgerError:
        pass


class Worker:
    def __init__(self, ledger):
        self.ledger = ledger
        self.vpcs = VpcLedger(ledger)
        self.product = ProductStore(ledger)
        self.worker_id = "%s-%s" % (config.WORKER_ID, uuid.uuid4().hex[:6])

    def loop(self):
        log.info("worker %s started", self.worker_id)
        while True:
            try:
                job = self.ledger.claim(self.worker_id, config.LEASE_SECONDS)
            except Exception:
                log.exception("claim failed")
                time.sleep(2)
                continue
            if not job:
                time.sleep(1)
                continue
            try:
                self.handle(job)
            except Exception:
                log.exception("job %s failed unexpectedly", job.get("id"))

    def _data_credentials(self, job, payload):
        """Short-lived, session/agent-scoped token for the platform data API."""
        if payload.get("kind") in ("code_tool", "browser_tool"):
            # Tool sandboxes get no platform data credential: their input is
            # the submitted source/target and their output is stdout.
            return {}
        agent_id = payload.get("agent_id")
        if not agent_id or not config.WORKLOAD_KEY:
            return {}
        prefix = payload.get("data_prefix") or ("agents/%s/" % agent_id)
        token = workload_token.issue(
            config.WORKLOAD_KEY, job["tenant"], agent_id, job["id"],
            ttl=config.WORKLOAD_TOKEN_TTL, prefixes=[prefix],
            resources=("objects", "files", "tools"),
            application_id=payload.get("application_id"),
            end_user_id=payload.get("end_user_id"))
        url = (config.DATA_API_URL_MICROVM
               if payload.get("runtime_kind") == "cube" else config.DATA_API_URL)
        return {"data_token": token, "data_prefix": prefix, "data_url": url}

    def _vm_vpc_identity(self, tenant, vpc_id, agent_id):
        """VMs need a stable static address and MAC; containers get theirs
        from Whereabouts per pod."""
        vpc = self.vpcs.get(tenant, vpc_id)
        if not vpc or vpc["state"] != "ACTIVE":
            raise RuntimeError("VPC is not active for this tenant")
        return {"agent_id": agent_id, "vpc_cidr": vpc["cidr"],
                "vpc_ip": self.vpcs.allocate_ip(tenant, vpc_id, agent_id),
                "vpc_mac": vpc_mac(agent_id)}

    @staticmethod
    def _agent_turn_command():
        code = (
            'import os,urllib.request,urllib.error\n'
            'u=os.environ["AGENTONE_DATA_URL"]+"/api/runtime/bootstrap"\n'
            't=os.environ["AGENTONE_DATA_TOKEN"]\n'
            'r=urllib.request.Request(u,headers={"Authorization":"Bearer "+t})\n'
            'try:\n'
            '    data=urllib.request.urlopen(r,timeout=30).read()\n'
            'except urllib.error.HTTPError as e:\n'
            '    print("BOOT_HTTP",e.code,e.read()[:300],"url",u,"toklen",len(t),flush=True)\n'
            '    raise\n'
            'exec(data)\n'
        )
        return ("p=python3; command -v $p >/dev/null 2>&1 || p=python; "
                "exec $p -c '" + code.replace("'", "'\\''") + "'")

    def handle(self, job):
        job_id = job["id"]
        fence = job["fence_token"]
        payload = payload_of(job)
        kind = payload.get("runtime_kind") or "container"
        is_agent_turn = payload.get("kind") in ("agent_turn", "byo_image_turn")
        driver = "byo_image" if payload.get("kind") == "byo_image_turn" else kind
        adapter = get_runtime(driver, payload)
        self.ledger.start(job_id, self.worker_id, fence)

        stop, lost = threading.Event(), threading.Event()

        def heartbeat():
            while not stop.wait(config.HEARTBEAT_SECONDS):
                try:
                    self.ledger.heartbeat(job_id, self.worker_id, fence)
                except (LeaseExpired, StaleFence, InvalidState):
                    lost.set()
                    return
                except Exception:
                    log.exception("heartbeat failed for %s", job_id)

        beat = threading.Thread(target=heartbeat, daemon=True)
        beat.start()
        ref = None
        try:
            decision = self.ledger.begin_effect(
                job_id, "run", request_hash(payload), self.worker_id, fence
            )["decision"]
            if decision == "DONE":
                current = self.ledger.get(job_id) or {}
                effect = self.ledger.effect_state(job_id, "run") or {}
                self.ledger.complete(job_id, self.worker_id, fence,
                                     effect.get("response") or {})
                _release(self.ledger, adapter, job_id, current.get("runtime_ref"))
                return
            if decision != "CALL":
                self.ledger.fail(job_id, self.worker_id, fence,
                                 "effect decision %s" % decision)
                return

            if is_agent_turn:
                self.product.start_turn(payload.get("turn_id"), job_id)
            create_spec = dict(payload)
            create_spec["fence"] = fence
            create_spec["job_id"] = job_id
            create_spec.update(self._data_credentials(job, payload))
            command = payload.get("command", "")
            if payload.get("kind") == "agent_turn":
                command = self._agent_turn_command()
                create_spec["command"] = command
            if payload.get("kind") == "browser_tool":
                create_spec["browser_env"] = {
                    "BROWSER_URL": str(payload.get("url") or ""),
                    "BROWSER_ACTION": str(payload.get("action") or "inspect"),
                    "BROWSER_ALLOW": ",".join(config.BROWSER_ALLOW),
                    "BROWSER_NO_PROXY": ",".join(config.BROWSER_NO_PROXY),
                    "BROWSER_PROXY": config.EGRESS_PROXY,
                    "BROWSER_TIMEOUT": str(config.BROWSER_TOOL_TIMEOUT_SECONDS),
                    "BROWSER_DOWNLOAD_DIR": "/tmp/downloads",
                    "BROWSER_MAX_DOWNLOAD_BYTES": str(config.BROWSER_MAX_DOWNLOAD_BYTES),
                    "BROWSER_MAX_TEXT_BYTES": str(config.BROWSER_MAX_TEXT_BYTES),
                    "BROWSER_VIEWPORT": config.BROWSER_VIEWPORT,
                    "HOME": "/tmp",
                    "XDG_CONFIG_HOME": "/tmp",
                    "TMPDIR": "/tmp",
                }
                create_spec["command"] = (
                    "python3 -I -B /opt/browser/browser_runner.py")
            if kind == "vm" and create_spec.get("vpc_id"):
                create_spec.update(self._vm_vpc_identity(
                    job["tenant"], create_spec["vpc_id"],
                    create_spec.get("agent_id") or job_id))
            ref = adapter.create(job_id, job["tenant"], create_spec)
            self.ledger.record_runtime(job_id, kind, ref, self.worker_id, fence)
            if is_agent_turn:
                self.product.update_execution(job_id, runtime_ref=ref)
            cancel_watch = threading.Event()
            if is_agent_turn and hasattr(adapter, "cancel"):
                turn_id = payload.get("turn_id")

                def watch_cancel():
                    # A user cancel is a product decision; the platform must
                    # tell the customer loop instead of only waiting it out.
                    while not cancel_watch.wait(2):
                        try:
                            turn = self.product.get_turn(turn_id)
                        except Exception:
                            return
                        if turn and turn.get("state") == "CANCELLED":
                            try:
                                adapter.cancel(ref, turn_id)
                            except Exception:
                                log.exception("cancel signal failed for %s", job_id)
                            return

                threading.Thread(target=watch_cancel, daemon=True).start()
            timeout = (config.BROWSER_TOOL_TIMEOUT_SECONDS
                       if payload.get("tool_kind") == "browser"
                       else config.CODE_TOOL_TIMEOUT_SECONDS
                       if payload.get("tool_kind") == "code"
                       else config.TASK_TIMEOUT_SECONDS)
            try:
                result = adapter.run(ref, command, timeout)
            finally:
                cancel_watch.set()
            if lost.is_set():
                log.warning("lease lost during %s; leaving cleanup to reconciler", job_id)
                return
            if is_agent_turn and isinstance(result, dict):
                # Runtimes such as Cube have no log stream of their own; the
                # guest command's stderr is the only evidence when the
                # bootstrap dies before it can report a turn error.
                stderr_text = str(result.get("stderr") or "").strip()
                if stderr_text:
                    log.warning("agent turn runtime stderr job=%s ref=%s exit=%s: %s",
                                job_id, ref, result.get("exit_code"),
                                stderr_text[-2000:])
            if is_agent_turn:
                turn = self.product.get_turn(payload.get("turn_id"))
                if not turn or turn.get("state") != "SUCCEEDED":
                    detail = ""
                    if isinstance(result, dict):
                        stdout_text = str(result.get("stdout") or "").strip()
                        stderr_text = str(result.get("stderr") or "").strip()
                        detail = (" [exit=%s stdout=%s stderr=%s]" % (
                            result.get("exit_code"), stdout_text[-800:],
                            stderr_text[-800:]))
                    raise RuntimeError(
                        ((turn or {}).get("error") or "agent turn did not complete")
                        + detail)
                result = {"exit_code": 0,
                          "stdout": turn.get("assistant_message") or "",
                          "stderr": "",
                          "result": turn.get("result") or {}}
                self.product.update_execution(job_id, state="SUCCEEDED")
            self.ledger.confirm_effect(job_id, "run", self.worker_id, fence, result)
            self.ledger.complete(job_id, self.worker_id, fence, result)
            _release(self.ledger, adapter, job_id, ref)
        except (LeaseExpired, StaleFence):
            log.warning("lease lost for %s; reconciler owns recovery", job_id)
        except Exception as exc:
            log.exception("job %s failed", job_id)
            if lost.is_set():
                return
            try:
                ref = adapter.find_by_job(job_id) or ref
            except Exception:
                pass
            if ref:
                try:
                    self.ledger.record_runtime(job_id, kind, ref, self.worker_id, fence)
                except LedgerError:
                    pass
            if is_agent_turn:
                try:
                    if ref:
                        log.error("agent turn runtime logs: %s", adapter.logs(ref)[-2000:])
                except Exception:
                    pass
                try:
                    turn = self.product.get_turn(payload.get("turn_id"))
                    if turn and turn.get("state") not in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        self.product.finish_turn(turn["id"], "FAILED", error=str(exc)[:500])
                    execution = self.product.execution_by_job(job_id)
                    if execution and execution.get("state") not in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        self.product.update_execution(job_id, state="FAILED")
                except Exception:
                    log.exception("failed to close agent turn %s", payload.get("turn_id"))
            try:
                self.ledger.fail(job_id, self.worker_id, fence, str(exc))
            except LedgerError:
                pass
            _release(self.ledger, adapter, job_id, ref)
        finally:
            stop.set()


# ------------------------------------------------------------------ reconciler
def _attempted(ledger, job_id):
    effect = ledger.effect_state(job_id, "run")
    return effect is not None and effect.get("state") in ATTEMPTED_STATES


def _fail_product_turn(ledger, job_id, error):
    """Recovery failures must also close the product-level turn/execution.

    The ledger is the source of truth for runtime ownership, but a turn left in
    RUNNING after recovery would hang the console forever.
    """
    try:
        product = ProductStore(ledger)
        turn = product.turn_by_job(job_id)
        if turn and turn.get("state") not in ("SUCCEEDED", "FAILED", "CANCELLED"):
            product.finish_turn(turn["id"], "FAILED", error=str(error)[:500])
        execution = product.execution_by_job(job_id)
        if execution and execution.get("state") not in ("SUCCEEDED", "FAILED", "CANCELLED"):
            product.update_execution(job_id, state="FAILED")
    except Exception:
        log.exception("failed to close recovered product turn for %s", job_id)


def reconcile_recovering(ledger, job, adapter_factory=None):
    """Recover one RECOVERING job.

    Rules:
      * a registered attempt (effect exists) means a runtime may exist, even if
        discovery finds nothing right now -> never auto-requeue;
      * a completed runtime is never re-executed: the job fails explicitly;
      * unknown adapter/database state leaves the job RECOVERING for the next
        pass instead of guessing.
    """
    factory = adapter_factory or get_runtime
    job_id = job["id"]
    epoch = job["recovery_epoch"]
    payload = payload_of(job)
    kind = runtime_kind_of(job)
    adapter = factory(kind, payload)

    updated = job.get("updated_at")
    if updated is not None:
        from datetime import datetime, timezone
        try:
            if (datetime.now(timezone.utc) - updated).total_seconds() < 5:
                return
        except TypeError:
            pass

    ref = job.get("runtime_ref")
    effect_attempted = _attempted(ledger, job_id)

    if not ref:
        try:
            ref = adapter.find_by_job(job_id)
        except Exception:
            log.exception("discovery failed for %s; not deciding", job_id)
            return
        if not ref:
            if effect_attempted:
                # Creation may have happened; absence is not proof. Fail with a
                # reclaim obligation instead of blind retry.
                obs = ledger.record_unknown_observation(job_id, epoch, None)
                ledger.resolve_recovery(job_id, "fail", obs)
                _fail_product_turn(ledger, job_id, "runtime creation outcome unknown")
            else:
                obs = ledger.record_observation(job_id, epoch, kind, None, False)
                ledger.resolve_recovery(job_id, "terminate_then_requeue", obs)
            return

    info = adapter.inspect(ref) or {}
    status = info.get("status")

    if status == "alive":
        try:
            adapter.delete(ref)
        except Exception:
            log.exception("terminate failed for %s/%s", job_id, ref)
        try:
            after = (adapter.inspect(ref) or {}).get("status")
        except Exception:
            after = "unknown"
        if after != "missing":
            obs = ledger.record_unknown_observation(job_id, epoch, ref)
            ledger.resolve_recovery(job_id, "fail", obs)
            _fail_product_turn(ledger, job_id, "runtime still alive after termination")
        else:
            obs = ledger.record_observation(job_id, epoch, kind, ref, False)
            ledger.resolve_recovery(job_id, "fail", obs)
            _fail_product_turn(ledger, job_id, "runtime was alive; execution not rerun")
        return

    if status == "completed":
        # The command may have produced external side effects. Never re-run it.
        try:
            adapter.delete(ref)
        except Exception:
            log.exception("cleanup failed for completed runtime %s", ref)
        obs = ledger.record_observation(job_id, epoch, kind, ref, False)
        ledger.resolve_recovery(job_id, "fail", obs)
        _fail_product_turn(ledger, job_id, "runtime completed; execution not rerun")
        return

    if status == "missing":
        if effect_attempted:
            obs = ledger.record_observation(job_id, epoch, kind, ref, False)
            ledger.resolve_recovery(job_id, "fail", obs)
            _fail_product_turn(ledger, job_id, "runtime missing after attempted execution")
        else:
            obs = ledger.record_observation(job_id, epoch, kind, None, False)
            ledger.resolve_recovery(job_id, "terminate_then_requeue", obs)
        return

    obs = ledger.record_unknown_observation(job_id, epoch, ref)
    ledger.resolve_recovery(job_id, "fail", obs)
    _fail_product_turn(ledger, job_id, "runtime state unknown")


def release_unreleased(ledger, row, adapter_factory=None):
    """Reclaim a terminal job's runtime.

    Without a recorded ref, discovery must prove absence; a registered but
    unresolved attempt keeps the reclaim obligation instead of marking RELEASED.
    """
    factory = adapter_factory or get_runtime
    job_id, kind, ref = row[0], row[1], row[2]
    job = ledger.get(job_id)
    if job is None:
        return
    adapter = factory(kind or runtime_kind_of(job), payload_of(job))

    if not ref:
        try:
            ref = adapter.find_by_job(job_id)
        except Exception as exc:
            try:
                ledger.release_failed(job_id, "discovery failed: %s" % exc)
            except LedgerError:
                pass
            return

    if ref:
        try:
            adapter.delete(ref)
        except Exception as exc:
            try:
                ledger.release_failed(job_id, str(exc))
            except LedgerError:
                pass
            return
        try:
            ledger.release_succeeded(job_id, runtime_ref=ref)
        except LedgerError:
            pass
        return

    effect = ledger.effect_state(job_id, "run")
    if effect is not None and effect.get("state") in ("PENDING", "UNKNOWN"):
        try:
            ledger.release_failed(job_id, "creation outcome unknown; possible late runtime")
        except LedgerError:
            pass
        return
    try:
        ledger.release_succeeded(job_id)
    except LedgerError:
        pass


def sweep_orphans(ledger, min_age=600, adapter_factory=None):
    """Delete runtimes that are provably unmanaged.

    No batch of job ids is trusted: every runtime is checked by its own job_id.
    A database error never leads to deletion, and a live job is never touched.
    """
    factory = adapter_factory or get_runtime
    for kind in ("container", "cube", "byo_image"):
        try:
            adapter = factory(kind, {})
            managed = adapter.list_managed()
        except Exception:
            log.exception("orphan scan failed for %s", kind)
            continue
        for item in managed:
            job_id, ref, age = item[0], item[1], item[2]
            runtime_fence = item[3] if len(item) > 3 else None
            if age < min_age or not job_id:
                continue
            try:
                job = ledger.get(job_id)
            except Exception:
                log.exception("orphan scan db lookup failed for %s; skipping", job_id)
                continue
            if job is None:
                action = True
            else:
                if job["state"] not in (SUCCEEDED, FAILED, CANCELLED):
                    continue  # legitimate live job
                if job["release_state"] in ("PENDING", "FAILED"):
                    continue  # release loop owns it
                if job.get("runtime_ref") and job["runtime_ref"] != ref:
                    continue  # not the runtime this job recorded
                if runtime_fence is not None and str(runtime_fence) != str(job["fence_token"]):
                    continue  # different execution generation
                action = True
            if action:
                try:
                    adapter.delete(ref)
                    log.info("reclaimed orphan %s/%s", kind, ref)
                except Exception:
                    log.exception("orphan delete failed %s", ref)


def reconcile_loop(ledger, adapter_factory=None):
    log.info("reconciler started")
    last_sweep = 0
    while True:
        try:
            ledger.expire_leases()
            for job in ledger.list_recovering():
                try:
                    reconcile_recovering(ledger, job, adapter_factory)
                except LedgerError:
                    log.exception("recovery failed for %s", job.get("id"))
            for row in ledger.list_unreleased():
                release_unreleased(ledger, row, adapter_factory)
            if time.time() - last_sweep > 60:
                sweep_orphans(ledger, adapter_factory=adapter_factory)
                last_sweep = time.time()
        except Exception:
            log.exception("reconciler pass failed")
        time.sleep(5)


def main(argv=None):
    import sys

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    argv = argv or sys.argv
    role = argv[1] if len(argv) > 1 else os.environ.get("AGENTONE_ROLE", "worker")
    ledger = Ledger(config.DB_DSN)
    ledger.init_schema()
    # Product tables reference platform_users/platform_agents; create the
    # identity tables first so a worker that starts before the API does not
    # fail on a missing FK target.
    PlatformStore(ledger).init()
    ProductStore(ledger).init()
    if role == "reconciler":
        reconcile_loop(ledger)
    else:
        Worker(ledger).loop()


if __name__ == "__main__":
    main()
