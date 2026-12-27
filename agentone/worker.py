"""Worker and reconciler for the Phase 1 platform."""
import contextvars
import json
import hashlib
import logging
import math
import os
import threading
import time
import uuid
import urllib.error
import urllib.request

from provider.task_ledger import (
    Ledger, LeaseExpired, StaleFence, StaleObservation, InvalidState, LedgerError,
    SUCCEEDED, FAILED, CANCELLED,
    tenant_context,
)

from . import config, knowledge_index, memory_engine, memory_index, workload_token, startup
from .lease import LeaseLost
from .product import ProductStore
from .policy import PolicyStore
from . import loop_budget, loop_policy
from . import admission_worker, auto_resume, container_pool, workspace_staging, warm_pool
from . import tenant_scheduler
from .storage import S3
from .runtime import get_runtime, vpc_mac
from .store import PlatformStore
from .vpc import VpcLedger

log = logging.getLogger("agentone.worker")

ATTEMPTED_STATES = ("PENDING", "UNKNOWN", "CONFIRMED")
TERMINAL_TURN_STATES = ("SUCCEEDED", "FAILED", "CANCELLED")
RECOVERY_OWNER = "reconciler-%s" % uuid.uuid4().hex[:6]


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


def _stage(product, job_id, stage, detail=None):
    """Record a timing stage without ever failing the job for it."""
    try:
        product.record_execution_event(job_id, stage, detail)
    except Exception:
        log.exception("execution event %s failed for %s", stage, job_id)


def _release(ledger, adapter, job_id, ref, delete=True):
    if not ref:
        return
    if not delete:
        try:
            ledger.release_succeeded(job_id, runtime_ref=ref)
        except LedgerError:
            pass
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


class MemoryGatewayLLM:
    """Mem0 adapter using the platform gateway with a job-scoped credential."""

    def __init__(self, job, payload, worker):
        self.job = job
        self.payload = payload
        self.worker = worker

    def generate_response(self, messages, response_format=None):
        token = workload_token.issue(
            config.WORKLOAD_KEY, self.job["tenant"], self.payload["agent_id"],
            self.job["id"], ttl=90, resources=("memory_model",),
            identity_id=self.payload.get("identity_id"),
            service_id=self.payload.get("deployment_id"),
            tenant_id=self.job.get("tenant_id"))
        claims = workload_token.verify(config.WORKLOAD_KEY, token)
        claims.update(worker=self.worker, fence=self.job["fence_token"])
        token = workload_token.sign(config.WORKLOAD_KEY, claims)
        request = urllib.request.Request(
            config.DATA_API_URL.rstrip("/") + "/api/runtime/memory-model",
            data=json.dumps({"messages": messages}).encode(),
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=75) as reply:
                return json.loads(reply.read(100000))["text"]
        except urllib.error.HTTPError as exc:
            raise RuntimeError("memory gateway HTTP %s" % exc.code) from None
        except (OSError, ValueError, KeyError):
            raise RuntimeError("memory gateway unavailable") from None


class Worker:
    def __init__(self, ledger):
        self.ledger = ledger
        self.vpcs = VpcLedger(ledger)
        self.product = ProductStore(ledger)
        self.worker_id = "%s-%s" % (config.WORKER_ID, uuid.uuid4().hex[:6])

    def _run_control(self, job, payload, work):
        """Lease-guarded execution for jobs that create no runtime.

        The heartbeat starts before any AI call, and a lost lease stops the
        job from committing.  Index work is rebuildable; extraction output is
        candidates and never an in-place mutation of an accepted fact.
        """
        job_id = job["id"]
        fence = job["fence_token"]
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
                    # Do not keep working on an unconfirmed lease.
                    log.exception("control heartbeat failed for %s", job_id)
                    lost.set()
                    return

        def guard(connection=None):
            # Read the lease from PostgreSQL, not the last heartbeat's memory.
            if lost.is_set():
                return False
            if connection is not None:
                try:
                    self.ledger._require_owner(connection, job_id, self.worker_id, fence)
                except (LeaseExpired, StaleFence, InvalidState):
                    return False
                return True
            return self.ledger.check_lease(job_id, self.worker_id, fence)

        threading.Thread(target=contextvars.copy_context().run, args=(heartbeat,), daemon=True).start()
        try:
            decision = self.ledger.begin_effect(
                job_id, "run", request_hash(payload), self.worker_id, fence
            )["decision"]
            if decision == "DONE":
                effect = self.ledger.effect_state(job_id, "run") or {}
                self.ledger.complete(job_id, self.worker_id, fence,
                                     effect.get("response") or {})
                return
            if decision == "OBSERVE" and payload.get("kind") in (
                    "memory_index", "knowledge_ingest"):
                # Rebuildable index work: keep the UNKNOWN record, open a new
                # intent owned by this generation, then rebuild.
                effect = self.ledger.effect_state(job_id, "run") or {}
                self.ledger.reopen_unknown_effect(
                    job_id, "run", effect.get("fence_token"), fence,
                    self.worker_id)
                decision = "CALL"
            if decision != "CALL":
                self.ledger.fail(job_id, self.worker_id, fence,
                                 "effect decision %s" % decision)
                return
            if not guard():
                return
            result = work(guard)
            if not guard():
                log.warning("control job %s lost its lease; not committing", job_id)
                return
            self.ledger.confirm_effect(job_id, "run", self.worker_id, fence,
                                       result)
            self.ledger.complete(job_id, self.worker_id, fence, result)
            if payload.get("tool_version_id"):
                self.product.finish_tool_invocations_for_job(
                    job_id, "SUCCEEDED")
            _stage(self.product, job_id, "finished", {"state": "SUCCEEDED"})
        except LeaseLost:
            log.warning("control job %s lost its lease; stopping", job_id)
        except (LeaseExpired, StaleFence):
            log.warning("control job %s lost its lease", job_id)
        except Exception as exc:
            if lost.is_set():
                return
            log.exception("control job %s failed", job_id)
            try:
                self.ledger.fail(job_id, self.worker_id, fence, str(exc)[:500])
            except LedgerError:
                pass
            if payload.get("tool_version_id"):
                self.product.finish_tool_invocations_for_job(
                    job_id, "FAILED", error=str(exc)[:300])
            _stage(self.product, job_id, "finished",
                   {"state": "FAILED", "error": str(exc)[:300]})
        finally:
            stop.set()

    def _handle_memory_index(self, job, payload):
        return self._run_control(job, payload, lambda guard: memory_index.index_one(
            self.ledger, payload.get("target"), payload.get("id"),
            payload.get("owner_id"), payload.get("action") or "upsert",
            revision=payload.get("revision") or None, guard=guard))

    def _handle_memory_extract(self, job, payload):
        def work(guard):
            turn = self.product.get_turn(payload.get("turn_id"))
            if not turn or turn.get("state") != "SUCCEEDED":
                raise RuntimeError("turn is not successful; nothing to extract")
            messages = [{"role": "user", "content": str(turn.get("input") or "")}]
            if turn.get("assistant_message"):
                messages.append({"role": "assistant",
                                 "content": str(turn["assistant_message"])})
            result = memory_engine.extract(
                self.ledger, messages, payload.get("owner_id"),
                payload.get("agent_id"), session_id=payload.get("session_id"),
                application_id=payload.get("application_id"),
                end_user_id=payload.get("end_user_id"),
                scope=payload.get("scope") or "long_term", guard=guard,
                source_turn_id=turn["id"], memory_instance_id=payload.get("memory_instance_id"),
                deployment_id=payload.get("deployment_id"),
                project_id=payload.get("project_id"),
                llm=(MemoryGatewayLLM(job, payload, self.worker_id)
                     if payload.get("memory_instance_id") else None))
            return {"memories": result if isinstance(result, list) else result}
        return self._run_control(job, payload, work)

    def _handle_knowledge_ingest(self, job, payload):
        def work(guard):
            if payload.get("action") == "delete_document":
                return knowledge_index.delete_document(
                    self.ledger, payload.get("owner_id"),
                    payload.get("document_id"), guard=guard)
            return knowledge_index.ingest(
                self.ledger, payload.get("owner_id"),
                payload.get("version_id"), guard=guard)
        return self._run_control(job, payload, work)

    def _tool_loop(self):
        while True:
            try:
                job = self.ledger.claim(
                    self.worker_id, config.LEASE_SECONDS,
                    kinds=("code_tool", "browser_tool"), across_tenants=True)
            except Exception:
                log.exception("tool claim failed")
                time.sleep(2)
                continue
            if not job:
                time.sleep(config.CLAIM_IDLE_SECONDS)
                continue
            try:
                with tenant_context(job["tenant_id"]):
                    self.handle(job)
            except Exception:
                log.exception("tool job %s failed unexpectedly", job.get("id"))

    def loop(self):
        log.info("worker %s started", self.worker_id)
        if getattr(self, "product", None) is not None:
            threading.Thread(target=admission_worker.loop, args=(self.ledger,),
                             name="admission-promoter", daemon=True).start()
        if config.TOOL_CONSUMER_ENABLED and getattr(self, "product", None) is not None:
            threading.Thread(target=self._tool_loop, name="tool-consumer",
                             daemon=True).start()
        while True:
            try:
                exclude = (("code_tool", "browser_tool")
                           if config.TOOL_CONSUMER_ENABLED else None)
                if isinstance(self.ledger, Ledger):
                    job = tenant_scheduler.claim_fair(
                        self.ledger, self.worker_id, config.LEASE_SECONDS,
                        exclude_kinds=exclude)
                else:
                    # Minimal fake ledgers used by polling tests keep the
                    # legacy claim signature.
                    job = self.ledger.claim(
                        self.worker_id, config.LEASE_SECONDS,
                        exclude_kinds=exclude, across_tenants=True)
            except Exception:
                log.exception("claim failed")
                time.sleep(2)
                continue
            if not job:
                time.sleep(config.CLAIM_IDLE_SECONDS)
                continue
            try:
                with tenant_context(job["tenant_id"]):
                    self.handle(job)
            except Exception:
                log.exception("job %s failed unexpectedly", job.get("id"))

    @staticmethod
    def _data_credentials(job, payload):
        """Short-lived, session/agent-scoped token for the platform data API."""
        from . import runtime_credentials

        try:
            return runtime_credentials.data_env(job, payload)
        except ValueError:
            return {}

    def _vm_vpc_identity(self, tenant, vpc_id, agent_id):
        """VMs need a stable static address and MAC; containers get theirs
        from Whereabouts per pod."""
        vpc = self.vpcs.get(tenant, vpc_id)
        if not vpc or vpc["state"] != "ACTIVE":
            raise RuntimeError("VPC is not active for this tenant")
        return {"agent_id": agent_id, "vpc_cidr": vpc["cidr"],
                "vpc_ip": self.vpcs.allocate_ip(tenant, vpc_id, agent_id),
                "vpc_mac": vpc_mac(agent_id)}

    def _wait_pool_turn(self, turn_id, timeout):
        deadline = time.time() + max(1, int(timeout or config.TASK_TIMEOUT_SECONDS))
        while time.time() < deadline:
            turn = self.product.get_turn(turn_id) or {}
            state = turn.get("state")
            if state in ("SUCCEEDED", "FAILED", "CANCELLED"):
                return {"exit_code": 0 if state == "SUCCEEDED" else 1,
                        "stdout": turn.get("assistant_message") or "",
                        "stderr": turn.get("error") or ""}
            time.sleep(.2)
        raise TimeoutError("pool turn did not finish")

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
        if payload.get("kind") == "warm_pool":
            self.ledger.start(job_id, self.worker_id, fence)
            self.ledger.fail(job_id, self.worker_id, fence,
                             "pool reservation was recovered before resource creation")
            return
        if payload.get("kind") == "memory_index":
            return self._handle_memory_index(job, payload)
        if payload.get("kind") == "memory_extract":
            return self._handle_memory_extract(job, payload)
        if payload.get("kind") == "knowledge_ingest":
            return self._handle_knowledge_ingest(job, payload)
        kind = payload.get("runtime_kind") or "container"
        known_runtime_kinds = ("agent_turn", "byo_image_turn",
                               "code_tool", "browser_tool")
        if (payload.get("kind") and payload["kind"] not in known_runtime_kinds
                and not payload.get("runtime_kind")):
            # An older worker may claim a newer control job (for example
            # memory_index) during a rolling update; fail it cleanly instead of
            # treating it as a runtime with a missing command.
            self.ledger.start(job_id, self.worker_id, fence)
            try:
                self.ledger.fail(job_id, self.worker_id, fence,
                                 "unsupported job kind %r; upgrade the worker"
                                 % payload.get("kind"))
            except LedgerError:
                pass
            return
        is_agent_turn = payload.get("kind") in ("agent_turn", "byo_image_turn")
        if is_agent_turn:
            # Capacity allocation gate: a runtime job reserves one tenant slot
            # from claim through release.  Re-check atomically before either a
            # warm-pool hit or a cold runtime creation can consume capacity.
            if not tenant_scheduler.check_capacity_for_job(self.ledger, job):
                try:
                    tenant_scheduler.defer_claim(
                        self.ledger, job_id, self.worker_id, fence)
                    log.info("deferred %s for tenant capacity limit", job_id)
                except (LeaseExpired, StaleFence, InvalidState, LedgerError):
                    log.warning("could not defer over-limit job %s", job_id)
                return
            if not loop_policy.gate_claim(
                    self.product, job, payload, self.worker_id):
                return
        driver = "byo_image" if payload.get("kind") == "byo_image_turn" else kind
        adapter = get_runtime(driver, payload)
        if not is_agent_turn:
            self.ledger.start(job_id, self.worker_id, fence)
        _stage(self.product, job_id, "claimed",
               {"runtime_kind": kind, "request_id": payload.get("request_id")})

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

        beat = threading.Thread(target=contextvars.copy_context().run, args=(heartbeat,), daemon=True)
        beat.start()
        ref = None
        pool_hit = False
        container_pool_hit = False
        try:
            deadline = loop_budget.deadline(self.ledger, job_id) if is_agent_turn else None
            if deadline is None and is_agent_turn:
                deadline = payload.get("hard_deadline_at")
            if deadline is not None and time.time() >= deadline:
                raise TimeoutError("Loop runtime budget exhausted")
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
            from . import runtime_credentials
            create_spec["tenant_id"] = runtime_credentials.tenant_id(job)
            runtime_cfg = payload.get("runtime_config") or {}
            create_spec["resources"] = runtime_cfg.get("resources") or {}
            max_seconds = (runtime_cfg.get("lifecycle") or {}).get("max_seconds")
            if max_seconds:
                create_spec["max_seconds"] = int(max_seconds)
            if runtime_cfg.get("network_mode") in ("vpc", "both"):
                vpc_id = (runtime_cfg.get("network_config") or {}).get("vpc_id")
                if vpc_id:
                    create_spec["vpc_id"] = vpc_id
            create_spec.update(self._data_credentials(job, payload))
            command = payload.get("command", "")
            if payload.get("kind") == "agent_turn":
                command = self._agent_turn_command()
                create_spec["command"] = command
            if payload.get("kind") == "browser_tool":
                from . import limits
                lv = limits.resolve(self.ledger, keys=[
                    'browser_tool_timeout_seconds', 'browser_max_download_bytes',
                    'browser_max_text_bytes'])
                create_spec["tool_timeout_seconds"] = lv['browser_tool_timeout_seconds']
                create_spec["browser_env"] = {
                    "BROWSER_URL": str(payload.get("url") or ""),
                    "BROWSER_ACTION": str(payload.get("action") or "inspect"),
                    "BROWSER_ALLOW": ",".join(config.BROWSER_ALLOW),
                    "BROWSER_NO_PROXY": ",".join(config.BROWSER_NO_PROXY),
                    "BROWSER_PROXY": config.EGRESS_PROXY,
                    "BROWSER_TIMEOUT": str(lv['browser_tool_timeout_seconds']),
                    "BROWSER_DOWNLOAD_DIR": "/tmp/downloads",
                    "BROWSER_MAX_DOWNLOAD_BYTES": str(lv['browser_max_download_bytes']),
                    "BROWSER_MAX_TEXT_BYTES": str(lv['browser_max_text_bytes']),
                    "BROWSER_VIEWPORT": config.BROWSER_VIEWPORT,
                    "HOME": "/tmp",
                    "XDG_CONFIG_HOME": "/tmp",
                    "TMPDIR": "/tmp",
                }
                create_spec["command"] = (
                    "python3 -I -B /opt/browser/browser_runner.py")
            if payload.get("tool_kind") == "code":
                from . import limits
                create_spec["tool_timeout_seconds"] = limits.resolve(
                    self.ledger, keys=['code_tool_timeout_seconds']
                )['code_tool_timeout_seconds']
            if kind == "vm" and create_spec.get("vpc_id"):
                create_spec.update(self._vm_vpc_identity(
                    job["tenant"], create_spec["vpc_id"],
                    create_spec.get("agent_id") or job_id))
            _stage(self.product, job_id, "runtime_create_started", {"kind": kind})
            container_profile = (kind == "container"
                                 and payload.get("kind") == "agent_turn"
                                 and container_pool.enabled())
            if container_profile:
                # Pool profile comes from the job payload (set by enqueue_turn
                # from the service revision's runtime_config.pool.profile), so
                # register, queue attribution and claim all share one contract.
                # Previously this hashed the (empty) resources object, which
                # never matched the 'default' profile pods registered via the
                # pool runner.
                profile = payload.get("pool_profile") or "default"
                assigned = container_pool.ContainerPool(self.ledger).assign(
                    job_id, self.worker_id, fence, profile=profile)
                if assigned:
                    ref = assigned["pod"]
                    pool_hit = True
                    container_pool_hit = True
            cube_pool_spec = None
            if (kind == "cube" and payload.get("kind") == "agent_turn"
                    and warm_pool.enabled()):
                cube_pool_spec = warm_pool.spec_for_job(payload)
            if cube_pool_spec:
                ref = warm_pool.claim(
                    self.ledger, job_id, self.worker_id, fence,
                    spec=cube_pool_spec)
                if ref:
                    adapter.bind(ref, create_spec)
                    pool_hit = True
            if not ref:
                if cube_pool_spec:
                    create_spec = dict(create_spec)
                    create_spec["network"] = cube_pool_spec["network"]
                    create_spec["template"] = cube_pool_spec["template"]
                    if warm_pool.template_fingerprint(
                            adapter, cube_pool_spec) != cube_pool_spec["template_fingerprint"]:
                        raise RuntimeError("runtime template generation changed")
                ref = adapter.create(job_id, job["tenant"], create_spec)
                self.ledger.record_runtime(job_id, kind, ref, self.worker_id, fence)
            if (cube_pool_spec and not pool_hit
                    and warm_pool.template_fingerprint(
                        adapter, cube_pool_spec) != cube_pool_spec["template_fingerprint"]):
                raise RuntimeError("runtime template generation changed during creation")
            _stage(self.product, job_id, "runtime_created", {"ref": ref, "pool_hit": pool_hit})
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

                threading.Thread(target=contextvars.copy_context().run, args=(watch_cancel,), daemon=True).start()
            from . import limits
            tool_limits = limits.resolve(self.ledger, keys=[
                'browser_tool_timeout_seconds', 'code_tool_timeout_seconds'])
            timeout = (tool_limits['browser_tool_timeout_seconds']
                       if payload.get("tool_kind") == "browser"
                       else tool_limits['code_tool_timeout_seconds']
                       if payload.get("tool_kind") == "code"
                       else config.TASK_TIMEOUT_SECONDS)
            try:
                if deadline is not None:
                    timeout = min(timeout, math.ceil(deadline - time.time()))
                    if timeout <= 0:
                        raise TimeoutError("Loop runtime budget exhausted")
                if container_pool_hit:
                    # Container pool runner owns the pod and the guest process.
                    result = self._wait_pool_turn(payload.get("turn_id"), timeout)
                else:
                    # Cold runtimes and single-use Cube pool guests execute
                    # the bootstrap command directly.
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
                    if deadline is not None and time.time() >= deadline:
                        raise TimeoutError("Loop runtime budget exhausted")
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
            if payload.get("tool_version_id"):
                self.product.finish_tool_invocations_for_job(
                    job_id, "SUCCEEDED")
            _stage(self.product, job_id, "finished", {"state": "SUCCEEDED"})
            _release(self.ledger, adapter, job_id, ref,
                     delete=not container_pool_hit)
        except (LeaseExpired, StaleFence):
            log.warning("lease lost for %s; reconciler owns recovery", job_id)
        except Exception as exc:
            log.exception("job %s failed", job_id)
            if lost.is_set():
                return
            try:
                ref = (self.ledger.get(job_id) or {}).get("runtime_ref") or ref
                ref = ref or adapter.find_by_job(job_id)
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
                _close_runtime_turn(self.ledger, self.product, adapter,
                                    job_id, ref, self.worker_id, fence,
                                    payload.get("turn_id"), error=str(exc),
                                    adopted=False, delete=not container_pool_hit)
                return
            try:
                self.ledger.fail(job_id, self.worker_id, fence, str(exc))
            except LedgerError:
                # The reconciler or a newer owner is responsible for cleanup.
                return
            if payload.get("tool_version_id"):
                self.product.finish_tool_invocations_for_job(
                    job_id, "FAILED", error=str(exc)[:300])
            _stage(self.product, job_id, "finished",
                   {"state": "FAILED", "error": str(exc)[:300]})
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


def _close_adopted(ledger, product, adapter, job_id, ref, worker, fence, turn):
    """Close an adopted job and its product turn in one fence-checked tx."""
    return _close_adopted_atomic(ledger, product, adapter, job_id, ref, worker,
                                 fence, turn.get("id"),
                                 turn=turn)


def _close_adopted_atomic(ledger, product, adapter, job_id, ref, worker,
                          fence, turn_id, turn=None, error=None):
    return _close_runtime_turn(ledger, product, adapter, job_id, ref, worker,
                               fence, turn_id, turn=turn, error=error,
                               adopted=True)


def _close_runtime_turn(ledger, product, adapter, job_id, ref, worker, fence,
                        turn_id, *, turn=None, error=None, adopted,
                        delete=True):
    """Atomic close: lease/fence check and turn/execution/ledger update.

    The turn row is locked and read *inside* the transaction, so a callback
    that completed before the lock contributes its full result, and a monitor
    whose fence is gone cannot write product state at all.
    """
    fallback = turn or {}
    resolution = "adopt" if adopted else None
    try:
        with ledger._tx() as con:
            ledger._require_owner(con, job_id, worker, fence)
            rows = con.run(
                """SELECT t.state,t.assistant_message,t.result,t.error,
                          t.owner_id,s.agent_id,t.session_id
                     FROM agent_turns t
                     JOIN agent_sessions s ON s.id=t.session_id
                    WHERE t.id=:t AND t.job_id=:j FOR UPDATE OF t""",
                t=turn_id, j=job_id)
            if rows:
                (current, message, payload, stored_error, owner_id, agent_id,
                 session_id) = rows[0]
            elif fallback.get("state") in TERMINAL_TURN_STATES:
                # Unit tests may not persist product rows; production always
                # takes the locked branch above.
                current = fallback["state"]
                message = fallback.get("assistant_message") or ""
                payload = fallback.get("result") or {}
                stored_error = fallback.get("error")
                owner_id = fallback.get("owner_id")
                agent_id = fallback.get("agent_id")
                session_id = fallback.get("session_id")
            else:
                raise LedgerError("turn %s not found" % turn_id)

            if current == "SUCCEEDED":
                result = {"exit_code": 0, "stdout": message or "",
                          "stderr": "", "result": payload or {}}
                if not adopted:
                    confirmed = con.run(
                        """UPDATE ledger_effects SET state='CONFIRMED',
                                  response=(:r)::jsonb, updated_at=now()
                            WHERE job_id=:j AND effect_key='run' AND state='PENDING'
                              AND owner=:w AND fence_token=:f RETURNING effect_key""",
                        r=json.dumps(result), j=job_id, w=worker, f=fence)
                    if confirmed:
                        ledger._event(con, job_id, "effect_confirmed", {"key": "run"})
                con.run(
                    """UPDATE ledger_jobs SET state='SUCCEEDED', owner=NULL,
                           lease_until=NULL, result=(:r)::jsonb,
                           runtime_state=CASE WHEN :a THEN 'terminated' ELSE runtime_state END,
                           release_state=CASE WHEN runtime_ref IS NOT NULL
                                              THEN 'PENDING' ELSE 'NONE' END,
                           recovery_resolution=COALESCE(:resolution,recovery_resolution), updated_at=now()
                       WHERE id=:j""",
                    r=json.dumps(result), j=job_id, a=adopted, resolution=resolution)
                con.run("""UPDATE agent_executions SET state='SUCCEEDED',
                           updated_at=now() WHERE job_id=:j
                             AND state NOT IN ('SUCCEEDED','FAILED','CANCELLED')""",
                        j=job_id)
            elif current == "CANCELLED":
                con.run(
                    """UPDATE ledger_jobs SET state='CANCELLED', owner=NULL,
                           lease_until=NULL, runtime_state=CASE WHEN :a THEN 'terminated' ELSE runtime_state END,
                           release_state=CASE WHEN runtime_ref IS NOT NULL
                                              THEN 'PENDING' ELSE 'NONE' END,
                           recovery_resolution=COALESCE(:resolution,recovery_resolution), updated_at=now()
                       WHERE id=:j""", j=job_id, a=adopted, resolution=resolution)
                con.run("""UPDATE agent_executions SET state='CANCELLED',
                           updated_at=now() WHERE job_id=:j
                             AND state NOT IN ('SUCCEEDED','FAILED','CANCELLED')""",
                        j=job_id)
            else:
                message = str(stored_error or error or "runtime execution failed")[:500]
                if owner_id and con.run(
                        """SELECT 1 FROM loop_budgets WHERE job_id=:j
                            AND finished_at IS NULL AND deadline_at<=clock_timestamp()""",
                        j=job_id):
                    message = "Loop runtime budget exhausted"
                    loop_budget.cancel_children(ledger, con, job_id, owner_id)
                if current != "FAILED":
                    ProductStore.finish_turn_in_transaction(
                        con, turn_id, "FAILED", error=message)
                    current = "FAILED"
                con.run(
                    """UPDATE ledger_jobs SET state='FAILED', owner=NULL,
                           lease_until=NULL, last_error=:e,
                           runtime_state=CASE WHEN :a THEN 'terminated' ELSE runtime_state END,
                           release_state=CASE WHEN runtime_ref IS NOT NULL
                                              THEN 'PENDING' ELSE 'NONE' END,
                           recovery_resolution=COALESCE(:resolution,recovery_resolution), updated_at=now()
                       WHERE id=:j""", e=message, j=job_id, a=adopted, resolution=resolution)
                con.run("""UPDATE agent_executions SET state='FAILED',
                           updated_at=now() WHERE job_id=:j
                             AND state NOT IN ('SUCCEEDED','FAILED','CANCELLED')""",
                        j=job_id)
            ledger._event(con, job_id, "adopted_closed" if adopted else current.lower(),
                          {"worker": worker, "fence": fence,
                           "turn_state": current})
            if not adopted:
                detail = {"state": current}
                if current == "FAILED":
                    detail["error"] = message[:300]
                ProductStore.lock_session_events(con, job_id)
                con.run(
                    """INSERT INTO agent_execution_events(job_id,stage,detail)
                       VALUES(:j,'finished',(:d)::jsonb)""",
                    j=job_id, d=json.dumps(detail))
    except LedgerError:
        log.warning("job %s could not be closed by %s fence %s", job_id, worker, fence)
        return False
    if current == "FAILED" and owner_id:
        try:
            product.notify_event(owner_id, "turn_failed", {
                "turn_id": turn_id, "agent_id": agent_id,
                "session_id": session_id,
                "error": str(message or stored_error or error or "")[:300]})
        except Exception:
            log.warning("turn failure notification failed for %s", turn_id, exc_info=True)
    _release(ledger, adapter, job_id, ref, delete=delete)
    return True


def _monitor_adopted(ledger, product, adapter, job_id, ref, worker, fence,
                     turn_id, deadline, credentials=None):
    """Follow an adopted runtime until the guest turn finishes or time runs out."""
    next_beat = time.time() + config.HEARTBEAT_SECONDS
    while time.time() < deadline:
        if time.time() >= next_beat:
            try:
                ledger.heartbeat(job_id, worker, fence, config.LEASE_SECONDS)
            except (LeaseExpired, StaleFence, InvalidState):
                log.warning("adopted job %s lost its lease; monitor stops", job_id)
                return
            except Exception:
                # An unconfirmed lease must not be used for terminal writes.
                log.exception("adopted heartbeat failed for %s", job_id)
                return
            next_beat = time.time() + config.HEARTBEAT_SECONDS
        if credentials:
            job, token = credentials
            current = ledger.get(job_id)
            if (not current or current.get("state") != "RUNNING"
                    or current.get("owner") != worker or current.get("fence_token") != fence):
                return
            try:
                if adapter.publish_recovery_credential(ref, job, token):
                    log.info("published recovery credential for job %s fence %s", job_id, fence)
                credentials = None
            except Exception as exc:
                # Kubernetes exceptions can include API response bodies.
                log.warning("recovery credential delivery failed for job %s (%s)",
                            job_id, type(exc).__name__)
        try:
            turn = product.get_turn(turn_id)
        except Exception:
            turn = None
        if turn and turn.get("state") in TERMINAL_TURN_STATES:
            _close_adopted(ledger, product, adapter, job_id, ref, worker, fence, turn)
            return
        try:
            status = (adapter.inspect(ref) or {}).get("status")
        except Exception:
            status = "unknown"
        if status in ("missing", "completed"):
            # Give the guest's completion callback a short window to land.
            time.sleep(3)
            try:
                turn = product.get_turn(turn_id)
            except Exception:
                turn = None
            if turn and turn.get("state") in TERMINAL_TURN_STATES:
                _close_adopted(ledger, product, adapter, job_id, ref, worker, fence, turn)
                return
            error = "runtime exited without completing the turn (status=%s)" % status
            _close_adopted_atomic(ledger, product, adapter, job_id, ref, worker,
                                  fence, turn_id, error=error)
            return
        time.sleep(2)
    error = "adopted execution timed out"
    try:
        turn = product.get_turn(turn_id)
    except Exception:
        turn = None
    if turn and turn.get("state") in TERMINAL_TURN_STATES:
        # The guest won the race; close according to the product outcome.
        _close_adopted(ledger, product, adapter, job_id, ref, worker, fence, turn)
        return
    _close_adopted_atomic(ledger, product, adapter, job_id, ref, worker,
                          fence, turn_id, error=error)


def _adopt_alive(ledger, job, adapter, ref, product, monitor=True):
    """Adopt a live runtime whose worker was lost.

    Only agent turns qualify: their guest writes the product turn, so the
    outcome is recoverable.  Tool jobs have no durable result and keep the
    conservative terminate-and-fail path.
    """
    job_id = job["id"]
    payload = payload_of(job)
    if payload.get("kind") not in ("agent_turn", "byo_image_turn"):
        return False
    try:
        turn = product.turn_by_job(job_id)
    except Exception:
        log.exception("adopt lookup failed for %s", job_id)
        return False
    if not turn:
        return False
    obs = ledger.record_observation(
        job_id, job["recovery_epoch"], runtime_kind_of(job), ref, True)
    adopted = ledger.resolve_recovery(job_id, "adopt", obs, worker=RECOVERY_OWNER)
    fence = adopted["fence_token"]
    detail = product.get_turn(turn["id"]) or turn
    if detail and detail.get("state") in TERMINAL_TURN_STATES:
        _close_adopted(ledger, product, adapter, job_id, ref,
                       RECOVERY_OWNER, fence, detail)
        return True
    if not monitor:
        return True
    deadline = float(payload.get("deadline_at") or 0) or (
        time.time() + config.TASK_TIMEOUT_SECONDS + 30)
    deadline = min(deadline + 30, time.time() + config.TASK_TIMEOUT_SECONDS + 30)
    if payload.get("hard_deadline_at") is not None:
        deadline = min(deadline, payload["hard_deadline_at"])

    credentials = None
    pool_transfer = None
    kind = runtime_kind_of(job)
    try:
        if kind == "cube":
            checker = getattr(ledger, "runtime_pool_claim", None)
            if checker and checker(job_id, ref):
                pool_transfer = "cube"
        elif kind == "container":
            if container_pool.ContainerPool(ledger).claimed(ref, job_id):
                pool_transfer = "container"
    except Exception:
        log.warning("runtime ownership check failed for %s", job_id, exc_info=True)
    if (payload.get("kind") in ("agent_turn", "byo_image_turn")
            and hasattr(adapter, "publish_recovery_credential")
            and pool_transfer != "container"):
        # Pooled container pods obtain replacement credentials from the pool
        # runner channel; every other live runtime receives them through its
        # own adapter (Pod Secret mount or Cube control plane).  KubeVirt VM
        # guests use the boot-bound rekey proof channel instead.
        fenced_job = dict(job, fence_token=fence)
        if pool_transfer:
            fenced_job["pool_transfer"] = pool_transfer
        token = Worker._data_credentials(fenced_job, payload).get("data_token")
        if token:
            credentials = (fenced_job, token)
        else:
            log.warning("reconciler cannot issue recovery credential for job %s", job_id)
    threading.Thread(
        target=contextvars.copy_context().run,
        args=(_monitor_adopted, ledger, product, adapter, job_id, ref,
              RECOVERY_OWNER, fence, turn["id"], deadline, credentials),
        name="adopt-%s" % job_id[:8], daemon=True,
    ).start()
    log.info("adopted live runtime for %s; monitoring turn %s", job_id, turn["id"])
    return True


def reconcile_recovering(ledger, job, adapter_factory=None, product_factory=None,
                         monitor=True):
    """Recover one RECOVERING job.

    Rules:
      * a registered attempt (effect exists) means a runtime may exist, even if
        discovery finds nothing right now -> never auto-requeue;
      * a completed runtime is never re-executed: the job fails explicitly;
      * unknown adapter/database state leaves the job RECOVERING for the next
        pass instead of guessing.
    """
    job_id = job["id"]
    epoch = job["recovery_epoch"]
    payload = payload_of(job)
    control_kind = payload.get("kind")
    if control_kind in ("memory_index", "knowledge_ingest", "memory_extract"):
        # Control jobs own no runtime. Rebuildable index work is requeued;
        # extraction may have produced model side effects, so it is not rerun.
        if control_kind == "memory_extract" or int(job.get("attempts") or 0) >= 3:
            obs = ledger.record_unknown_observation(
                job_id, epoch, None, note="control job interrupted")
            ledger.resolve_recovery(job_id, "fail", obs,
                                    note="control job interrupted; review")
        else:
            obs = ledger.record_observation(job_id, epoch, None, None, False)
            ledger.resolve_recovery(job_id, "terminate_then_requeue", obs,
                                    note="control job requeued after lease loss")
        return
    kind = runtime_kind_of(job)
    if adapter_factory is None:
        adapter = get_runtime(kind, payload, ledger=ledger)
    else:
        adapter = adapter_factory(kind, payload)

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
        if effect_attempted:
            try:
                product = (product_factory or ProductStore)(ledger)
                if _adopt_alive(ledger, job, adapter, ref, product, monitor=monitor):
                    return
            except StaleObservation:
                log.warning("adopt raced for %s; leaving to the next pass", job_id)
                return
            except Exception:
                # Never fall through to terminate after a partial adopt decision.
                log.exception("adopt failed for %s; leaving to the next pass", job_id)
                return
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

    if status in ("completed", "missing"):
        # A guest may have written a successful turn before the worker died.
        # The turn is authoritative: close the ledger to it instead of failing.
        try:
            product = (product_factory or ProductStore)(ledger)
            turn = product.turn_by_job(job_id)
            if turn and turn.get("state") == "SUCCEEDED":
                detail = product.get_turn(turn["id"]) or turn
                obs = ledger.record_observation(job_id, epoch, kind, ref, False)
                ledger.complete_recovery(job_id, obs, RECOVERY_OWNER, {
                    "exit_code": 0,
                    "stdout": str(detail.get("assistant_message") or ""),
                    "stderr": "",
                    "result": detail.get("result") or {},
                })
                product.update_execution(job_id, state="SUCCEEDED")
                _release(ledger, adapter, job_id, ref)
                return
        except Exception:
            log.exception("successful-turn recovery check failed for %s", job_id)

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
    helper_kinds = ("files", "vm-reader")
    for kind in ("container", "cube", "vm", "byo_image"):
        try:
            adapter = factory(kind, {})
            managed = adapter.list_managed()
        except Exception:
            log.exception("orphan scan failed for %s", kind)
            continue
        for item in managed:
            job_id, ref, age = item[0], item[1], item[2]
            runtime_fence = item[3] if len(item) > 3 else None
            helper_kind = item[4] if len(item) > 4 else None
            if age < min_age:
                continue
            if helper_kind in helper_kinds:
                # Short-lived helper pods never outlive their operation; an old
                # one was abandoned by a crashed caller.
                try:
                    adapter.delete(ref)
                    log.info("reclaimed orphan helper %s/%s", helper_kind, ref)
                except Exception:
                    log.exception("orphan helper delete failed %s", ref)
                continue
            if not job_id:
                continue
            try:
                job = ledger.get(job_id, across_tenants=True)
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
                if job["release_state"] == "TRANSFERRED":
                    try:
                        if ledger.runtime_has_active_owner(kind, ref, across_tenants=True):
                            continue
                    except Exception:
                        log.exception("could not resolve transferred runtime ownership")
                        continue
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


def _maintain_derived_state(ledger):
    memory_cursors = {"item": "", "fact": ""}
    last_storage_audit = 0
    while True:
        try:
            ProductStore(ledger).recover_stale_releases()
        except Exception:
            log.exception("release ticket maintenance failed")
        try:
            memory_index.expire_facts(ledger)
            memory_index.reconcile_pending(ledger)
        except Exception:
            log.exception("Memory maintenance failed")
        for target, cursor in memory_cursors.items():
            try:
                memory_cursors[target] = memory_index.audit_index_page(
                    ledger, target, after=cursor)
            except Exception:
                log.exception("Memory vector audit failed for %s", target)
        try:
            from .capabilities import CapabilityStore
            caps = CapabilityStore(ledger)
            caps.expire_tool_sessions()
            caps.recover_stale_tool_invocations()
            from . import tool_runtime
            tool_runtime.reconcile(ledger)
        except Exception:
            log.exception("tool session maintenance failed")
        try:
            ProductStore(ledger).collect_expired_workspace_artifacts()
            workspace_staging.cleanup(ledger, S3())
            if time.time() - last_storage_audit > 600:
                workspace_staging.audit_storage(ledger, S3())
                last_storage_audit = time.time()
        except Exception:
            log.exception("workspace maintenance failed")
        time.sleep(60)


def _session_idle_loop(ledger):
    product = ProductStore(ledger)
    while True:
        try:
            closed = product.expire_idle_sessions()
            if closed:
                log.info("idle sessions reclaimed: %s", closed)
        except Exception:
            log.exception("session idle reclaim failed")
        time.sleep(300)


def _weighted_desired(budget, profiles, pending_by_profile, weights):
    """Floor-weighted, conserving integer pool-target allocation.

    A profile's share is its pending count weighted by its configured weight,
    scaled so the floors sum to at most the total budget; the rounding
    remainder is handed to the busiest profiles first so no target is ever
    silently lost to floor rounding.  Setting weights lets an operator bias a
    profile (the v64d 'weight' field now participates instead of being echoed).

    Returns a dict profile -> desired (0..budget) that always sums to budget
    when there is any pending work, or zeros for a fully idle pool.
    """
    active = [p for p in profiles if int(pending_by_profile.get(p, 0)) > 0]
    base = {p: 0 for p in profiles}  # idle profiles get a zero target
    if not active:
        return base
    weighted = {}
    total_weight = 0
    for p in active:
        w = max(1, int(weights.get(p, 1)))
        weighted[p] = w * int(pending_by_profile.get(p, 0))
        total_weight += weighted[p]
    used = 0
    for p in active:
        base[p] = (weighted[p] * budget) // total_weight
        used += base[p]
    remainder = budget - used
    if remainder > 0:
        order = sorted(
            active,
            key=lambda p: (
                (weighted[p] * budget) % total_weight / total_weight, p),
            reverse=True)
        for i in range(remainder):
            base[order[i % len(order)]] += 1
    return base


def _pool_sizer_pass(pool):
    """One queue-driven per-profile target decision pass."""
    pending_by_profile = pool.profile_pending() or {"default": 0}
    targets = pool.targets()
    profiles = set(pending_by_profile) | {p["profile"] for p in targets}
    profiles.update(getattr(
        config, "CONTAINER_POOL_PROFILES", ("default",)))
    profiles.add("default")
    weights = {p["profile"]: int(p["weight"]) for p in targets}
    budget = pool.desired(
        int(sum(pending_by_profile.values())),
        cap=max(1, int(getattr(config, "CONTAINER_POOL_MAX", 4))))
    desired_by_profile = _weighted_desired(
        budget, profiles, pending_by_profile, weights)
    applied = {}
    for profile in sorted(profiles):
        pending = int(pending_by_profile.get(profile, 0))
        desired = desired_by_profile[profile]
        pool.set_target(profile, desired,
                        pool.ready_count(profile), pending,
                        weight=weights.get(profile, 1))
        applied[profile] = {"desired": desired, "pending": pending,
                            "weight": weights.get(profile, 1)}
    try:
        if warm_pool.autoscale_enabled():
            warm_pool.sizer_pass(pool.ledger)
    except Exception:
        log.exception("cube pool sizer failed")
    return applied


def _pool_sizer(ledger):
    from . import container_pool

    pool = container_pool.ContainerPool(ledger)
    while True:
        try:
            _pool_sizer_pass(pool)
        except Exception:
            log.exception("pool sizer failed")
        interval = int(getattr(
            config, "CONTAINER_POOL_SIZER_INTERVAL_SECONDS", 30))
        cube_interval = int(getattr(
            config, "CUBE_POOL_SIZER_INTERVAL_SECONDS", 30))
        time.sleep(max(1, min(interval, cube_interval)))


def _memory_retention_loop(ledger):
    from .capabilities import CapabilityStore
    caps = CapabilityStore(ledger)
    while True:
        try:
            expired = caps.expire_retained()
            if expired.get("facts") or expired.get("items"):
                log.info("memory retention expired %s", expired)
        except Exception:
            log.exception("memory retention pass failed")
        time.sleep(3600)


def reconcile_loop(ledger, adapter_factory=None):
    log.info("reconciler started")
    pool_manager = warm_pool.CubePoolManager(ledger, get_runtime)
    threading.Thread(target=pool_manager.loop, name="cube-warm-pool", daemon=True).start()
    threading.Thread(target=_maintain_derived_state, args=(ledger,),
                     name="derived-state-maintenance", daemon=True).start()
    threading.Thread(target=auto_resume.loop, args=(ledger,),
                     name="auto-resume", daemon=True).start()
    threading.Thread(target=_memory_retention_loop, args=(ledger,),
                     name="memory-retention", daemon=True).start()
    threading.Thread(target=_session_idle_loop, args=(ledger,),
                     name="session-idle", daemon=True).start()
    threading.Thread(target=_pool_sizer, args=(ledger,),
                     name="pool-sizer", daemon=True).start()
    from . import container_pool_autoscaler
    threading.Thread(target=container_pool_autoscaler.loop, args=(ledger,),
                     name="container-pool-autoscaler", daemon=True).start()
    last_sweep = 0
    product = ProductStore(ledger)
    while True:
        try:
            for tenant_id in ledger.maintenance_tenants():
                with tenant_context(tenant_id):
                    loop_policy.expire_waiting(product)
                    loop_budget.expire_running(product)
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

    def init_database():
        ledger.init_schema()
        # Product tables reference platform_users/platform_agents; create the
        # identity tables first so a worker that starts before the API does
        # not fail on a missing FK target.
        PlatformStore(ledger).init()
        ProductStore(ledger).init()
        warm_pool.init_schema(ledger)
        PolicyStore(ledger).init()

    startup.run_startup(ledger, [init_database])
    if role == "reconciler":
        reconcile_loop(ledger)
    else:
        Worker(ledger).loop()


if __name__ == "__main__":
    main()
