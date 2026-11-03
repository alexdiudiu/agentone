import base64
import fcntl
import json
import logging
import os
import signal
import time
from pathlib import Path

from .adapter import DockerAdapter
from .cube import CubeAdapter
from .vm import VMAdapter
from .db import Store, TERMINAL

log = logging.getLogger("provider.worker")


class Worker:
    def __init__(self, store, adapter, workload=None, *, capability_adapters=None, managed_adapters=None):
        self.store, self.adapter = store, adapter
        self.adapters = adapter if isinstance(adapter, dict) else {"container": adapter}
        self.workload = Path(workload) if workload else Path(__file__).parent / "workload"
        self.stopping = False
        self.managed_adapters=managed_adapters or {}
        from .resource_reaper import ResourceReaper
        self.resource_reaper = ResourceReaper(store, capability_adapters)

    def release(self, lease, reason):
        self.store.set_lease(lease["id"], "RELEASING", reason=reason)
        try:
            children_released = self.resource_reaper.release_execution(lease['execution_id'])
        except Exception:
            # Preserve unresolved child reservations, but still reclaim the main.
            children_released = False
            log.warning('Capability cleanup remains unresolved: %s', lease['execution_id'])
        try:
            self.backend(lease).destroy(lease)
        except Exception as error:
            self.store.set_lease(lease["id"], "CLEANUP_FAILED", reason=reason, error=type(error).__name__)
            log.exception("Cleanup failed: %s", lease["id"])
            return False
        self.store.set_lease(lease["id"], "RELEASED", reason=reason)
        return children_released

    def recover(self):
        # 新 Worker 不续跑前任进程的未知作业，先以确定的失败结果收敛真实实例。
        processed = set()
        for lease in self.store.query("SELECT * FROM runtime_leases WHERE state!='RELEASED'"):
            eid = lease["execution_id"]
            processed.add(eid)
            state = self.store.query("SELECT state FROM infra_executions WHERE id=?", (eid,))[0]["state"]
            if state not in TERMINAL:
                self.store.job(eid, "FAILED", log="WORKER_RESTARTED")
                self.store.transition(eid, "FAILED", "WORKER_RESTARTED")
            self.release(lease, lease["release_reason"] or "WORKER_RESTARTED")
        # Child cleanup can outlive a successfully released main environment.
        for row in self.store.query("SELECT DISTINCT execution_id FROM capability_resource_leases WHERE state!='RELEASED'"):
            if row['execution_id'] not in processed:
                self.resource_reaper.release_execution(row['execution_id'])

    def backend(self, lease):
        # 保持原有单 Adapter 测试注入；生产按持久化的 provider 字段路由。
        if not isinstance(self.adapter, dict):
            return self.adapter
        return self.adapters[lease.get("provider", "container")]

    def collect(self, eid, container, adapter):
        total = 0
        for name in ("summary.json", "report.md"):
            data = adapter.get_file(container, name)
            total += len(data)
            if total > 1024 * 1024:
                raise ValueError("Artifact total exceeds limit")
            self.store.artifact(eid, name, data)

    def agent_prepare(self, execution, lease, instance, adapter):
        from .agent_domain import AgentDomain, packed
        from .conversation_protocol import PROTOCOL as V2_PROTOCOL
        protocol = json.loads(execution['request_json'])['_agent'].get('protocol')
        conversation = protocol == V2_PROTOCOL
        if conversation:
            from .conversations import Conversations
            source, context, files = Conversations(self.store).prepare(execution)
        else:
            source, context, files = AgentDomain(self.store).prepare(execution)
        runtime=None
        if conversation:
            from .runtime_assets import select
            from .harness_bindings import execution_bundle
            with self.store.tx() as con:bundle=execution_bundle(con,execution)
            runtime=select(bundle['runtime_fingerprints'] if bundle else None)
        if context.get('dependencies'):
            from .dependencies import Dependencies, ProvisionAbort
            checked_chunks=0
            def check():
                nonlocal checked_chunks
                checked_chunks+=1
                from .container_trust import enforce_execution
                enforce_execution(execution)
                if self.store.query('SELECT cancel_requested FROM infra_executions WHERE id=?',(execution['id'],))[0]['cancel_requested']:
                    raise ProvisionAbort('USER_CANCELED')
                if time.time()>=lease['expires_at']:
                    raise ProvisionAbort('LEASE_EXPIRED')
                if self.stopping:
                    raise ProvisionAbort('WORKER_STOPPED')
                (self.store.root/'worker-heartbeat').write_text(str(time.time()))
                if checked_chunks%100==0:
                    with self.store.tx() as con:
                        self.store.event(con,execution['id'],'DEPENDENCY_PROGRESS',json.dumps({'confirmed_chunks_at_least':checked_chunks-2}))
            dependency=context['dependencies']
            evidence=Dependencies().install(instance,dependency['dependency_profile'],dependency['dependency_sha256'],check)
            with self.store.tx() as con:
                self.store.event(con,execution['id'],'DEPENDENCY_READY',json.dumps(evidence))
        code = "import os; os.mkdir('/workspace/data',0o700)"
        if instance.exec_run(['python3', '-I', '-c', code]).exit_code:
            raise ValueError('Agent workspace setup failed')
        if context.get('capabilities'):
            adapter.put_file(instance, 'capability_client.py', runtime['capability_client_v2.py'] if conversation else Path(__file__).with_name('capability_client.py').read_bytes())
        adapter.put_file(instance, 'agent.py', source)
        if conversation:
            from .conversation_protocol import encode, CONTEXT_BYTES
            from .conversation_transport import put_context
            from .dependencies import ProvisionAbort
            def check_transfer():
                if self.store.query('SELECT cancel_requested FROM infra_executions WHERE id=?', (execution['id'],))[0]['cancel_requested']:
                    raise ProvisionAbort('USER_CANCELED')
                if time.time() >= lease['expires_at']:
                    raise ProvisionAbort('LEASE_EXPIRED')
                if self.stopping:
                    raise ProvisionAbort('WORKER_STOPPED')
            put_context(instance, adapter, encode(context, CONTEXT_BYTES), check_transfer)
            adapter.put_file(instance, 'conversation_protocol.py', runtime['conversation_protocol.py'])
            adapter.put_file(instance, 'model_protocol_v2.py', runtime['model_protocol_v2.py'])
        else:
            adapter.put_file(instance, 'agent-input.json', packed(context,20000).encode())
        runner = 'conversation_runner.py' if conversation else 'agent_runner.py'
        adapter.put_file(instance, 'analyze.py', runtime[runner] if conversation else Path(__file__).with_name(runner).read_bytes())
        for name, encoded in files.items():
            adapter.put_file(instance, 'data/' + name, base64.b64decode(encoded,validate=True))

    def agent_complete(self, execution, instance, adapter, log):
        from .agent_domain import AgentDomain, PROTOCOL, filename, packed
        raw = adapter.get_file(instance, 'agent-result.json')
        from .conversation_protocol import PROTOCOL as V2_PROTOCOL
        if json.loads(execution['request_json'])['_agent'].get('protocol') == V2_PROTOCOL:
            from .conversation_protocol import decode, validate_output, OUTPUT_BYTES
            from .conversations import Conversations
            payload = validate_output(decode(raw, OUTPUT_BYTES))
            names = payload.get('workspace_commit', {}).get('files', [])
            if len(names) > 8:
                raise ValueError('Workspace supports at most 8 committed files')
            files = {}
            for name in names:
                data = adapter.get_file(instance, 'data/' + name)
                if len(data) > 32000:
                    raise ValueError('Workspace file exceeds quota')
                files[name] = base64.b64encode(data).decode()
            return Conversations(self.store).complete(execution, payload, files, log)
        if len(raw) > 20000:
            raise ValueError('Agent result exceeds size')
        payload = json.loads(raw)
        if not isinstance(payload,dict) or payload.get('protocol') != PROTOCOL or not isinstance(payload.get('result'),dict):
            raise ValueError('Invalid Agent result contract')
        if set(payload) - {'protocol','result','workspace_commit'}:
            raise ValueError('Invalid Agent result fields')
        packed(payload['result'])
        commit = 'workspace_commit' in payload
        files = {}
        if commit:
            value = payload['workspace_commit']
            if not isinstance(value,dict) or set(value) != {'files'} or not isinstance(value['files'],list) or len(value['files']) > 8:
                raise ValueError('Invalid workspace commit')
            names = value['files']
            if len(set(filename(name) for name in names)) != len(names):
                raise ValueError('Duplicate workspace commit filenames')
            for name in names:
                data = adapter.get_file(instance, 'data/' + name)
                if len(data) > 32000:
                    raise ValueError('Workspace file exceeds quota')
                files[name] = base64.b64encode(data).decode()
        return AgentDomain(self.store).complete(execution, payload['result'], files, commit, log)

    def run_one(self, execution, lease):
        eid = execution["id"]
        request = json.loads(execution["request_json"])
        outcome, reason, job_state, exit_code, output = "FAILED", "PROVISION_FAILED", "FAILED", None, ""
        try:
            adapter = self.backend(lease)
            from .container_trust import enforce_execution
            enforce_execution(execution)
            container = adapter.create({**lease, 'task_kind':request.get('task_kind')})
            self.store.set_lease(lease["id"], "READY", container.id)
            container.start()
            if self.store.query("SELECT cancel_requested FROM infra_executions WHERE id=?", (eid,))[0]["cancel_requested"]:
                outcome, reason, job_state = "CANCELED", "USER_CANCELED", "CANCELED"
                return
            if hasattr(adapter, "evidence"):
                evidence = adapter.evidence(container)
                with self.store.tx() as con:
                    self.store.event(con, eid, "BACKEND_EVIDENCE", json.dumps(evidence, ensure_ascii=False))
            agent_task = request.get('task_kind') == 'byo_agent'
            if agent_task:
                self.agent_prepare(execution, lease, container, adapter)
            else:
                source = self.workload
                for name in ("analyze.py", "input.csv"):
                    adapter.put_file(container, name, (source / name).read_bytes())
            # 记录后端进程前已有运行事实；崩溃时依租约对应整个实例回收。
            self.store.transition(eid, "RUNNING")
            self.store.job(eid, "RUNNING")
            enforce_execution(execution)
            job_id = adapter.start_job(container, request["startup_delay_seconds"])
            deadline = time.monotonic() + request["timeout_seconds"]
            mailbox = None
            if agent_task and (any(request["_agent"].get(k+'_binding') for k in ('memory','mcp','model')) or request['_agent'].get('harness_sha256')):
                from .capability_mailbox import Mailbox
                mailbox = Mailbox(self.store, execution, lease, container,managed_adapters=self.managed_adapters)
            while True:
                enforce_execution(execution)
                row = self.store.query("SELECT cancel_requested FROM infra_executions WHERE id=?", (eid,))[0]
                if row["cancel_requested"]:
                    outcome, reason, job_state = "CANCELED", "USER_CANCELED", "CANCELED"
                    break
                if self.stopping:
                    reason = "WORKER_STOPPED"
                    break
                if time.time() >= lease["expires_at"]:
                    reason, job_state = "LEASE_EXPIRED", "TIMED_OUT"
                    break
                if time.monotonic() >= deadline:
                    reason, job_state = "EXECUTION_TIMEOUT", "TIMED_OUT"
                    break
                if mailbox is not None:
                    def check_capability():
                        from .dependencies import ProvisionAbort
                        enforce_execution(execution)
                        if self.store.query('SELECT cancel_requested FROM infra_executions WHERE id=?',(eid,))[0]['cancel_requested']:
                            raise ProvisionAbort('USER_CANCELED')
                        if time.time() >= lease['expires_at']:
                            raise ProvisionAbort('LEASE_EXPIRED')
                        if self.stopping:
                            raise ProvisionAbort('WORKER_STOPPED')
                        (self.store.root/'worker-heartbeat').write_text(str(time.time()))
                        if time.monotonic() >= deadline:
                            raise ProvisionAbort('EXECUTION_TIMEOUT')
                    mailbox.poll(check_capability)
                observed = adapter.job_state(job_id)
                (self.store.root / "worker-heartbeat").write_text(str(time.time()))
                if not observed["Running"]:
                    exit_code = observed["ExitCode"]
                    raw = adapter.get_file(container, "job.log")
                    output = raw[:65536].decode(errors="replace")
                    if exit_code:
                        reason = "JOB_EXIT_NONZERO"
                        break
                    self.store.transition(eid, "COLLECTING")
                    if agent_task:
                        if not self.agent_complete(execution, container, adapter, output):
                            outcome, reason, job_state = 'CANCELED', 'USER_CANCELED', 'CANCELED'
                            break
                    else:
                        self.collect(eid, container, adapter)
                    outcome, reason, job_state = "SUCCEEDED", "COMPLETED", "SUCCEEDED"
                    break
                time.sleep(0.2)
        except Exception as error:
            from .dependencies import ProvisionAbort
            if isinstance(error, ProvisionAbort):
                reason = error.reason
                if reason == 'USER_CANCELED':
                    outcome, job_state = 'CANCELED', 'CANCELED'
                elif reason in ('LEASE_EXPIRED', 'EXECUTION_TIMEOUT'):
                    job_state = 'TIMED_OUT'
            else:
                reason = "PROVIDER_ERROR:" + type(error).__name__
            log.exception("Execution failed: %s", eid)
        finally:
            self.store.job(eid, job_state, exit_code, output)
            # 先记录作业结果，清理状态独立；成功与释放是两个事实。
            self.store.transition(eid, outcome, None if outcome == "SUCCEEDED" else reason)
            self.release(lease, reason)

    def tick(self):
        from .lifecycle import Lifecycle
        Lifecycle(self.store).retry_pending()
        # 保留原释放原因，避免清理重试误写成另一种业务结果。
        # tick 与 run_one 串行；此处所有未释放租约都是先前遗留，不能永久占死容量。
        self.recover()
        admitted = self.store.admit()
        if admitted:
            self.run_one(*admitted)

    def serve(self):
        self.recover()
        from .health_monitor import HealthMonitor
        monitor = HealthMonitor(self.store)
        monitor.start()
        try:
            while not self.stopping:
                try:
                    self.tick()
                    (self.store.root / "worker-heartbeat").write_text(str(time.time()))
                except Exception:
                    log.exception("Worker tick failed; retrying")
                time.sleep(0.3)
        finally:
            monitor.stop()


def main():
    logging.basicConfig(level=logging.INFO)
    os.umask(0o077)
    from .planner import budget, disabled_backends
    budget()
    disabled_backends()
    store = Store()
    store.init()
    from .runtime_configuration import configure
    capability_configuration=configure(store)
    with (store.root / "worker.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        worker = Worker(store, {"container": DockerAdapter(), "microvm": CubeAdapter(), "vm": VMAdapter()},**capability_configuration)
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: setattr(worker, "stopping", True))
        worker.serve()


if __name__ == "__main__":
    main()
