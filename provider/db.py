import contextlib
import hashlib
import json
import os
import sqlite3
import time
import uuid
from pathlib import Path

TERMINAL = {"SUCCEEDED", "FAILED", "CANCELED"}


class Conflict(Exception):
    pass


class Store:
    def __init__(self, root=None):
        self.root = Path(root or os.environ.get("PROVIDER_DATA", "/data"))
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "provider.sqlite3"

    @contextlib.contextmanager
    def tx(self):
        con = sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys=ON")
        try:
            con.execute("BEGIN IMMEDIATE")
            yield con
            con.commit()

        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    def init(self):
        with contextlib.closing(sqlite3.connect(self.path)) as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript("""
            CREATE TABLE IF NOT EXISTS schema_version(version INTEGER PRIMARY KEY);
            INSERT OR IGNORE INTO schema_version VALUES(1);
            CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, role TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL);
            CREATE TABLE IF NOT EXISTS infra_executions(
              id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id), idem_key TEXT NOT NULL,
              request_hash TEXT NOT NULL, request_json TEXT NOT NULL, state TEXT NOT NULL,
              cancel_requested INTEGER NOT NULL DEFAULT 0, error TEXT,
              created_at REAL NOT NULL, updated_at REAL NOT NULL,
              UNIQUE(user_id,idem_key));
            CREATE TABLE IF NOT EXISTS runtime_leases(
              id TEXT PRIMARY KEY, execution_id TEXT NOT NULL REFERENCES infra_executions(id),
              provider TEXT NOT NULL, instance_name TEXT UNIQUE NOT NULL, backend_instance_id TEXT,
              state TEXT NOT NULL, expires_at REAL NOT NULL, cpu INTEGER NOT NULL,
              memory_mb INTEGER NOT NULL, release_reason TEXT, cleanup_error TEXT);
            CREATE TABLE IF NOT EXISTS runtime_jobs(
              id TEXT PRIMARY KEY, execution_id TEXT UNIQUE NOT NULL REFERENCES infra_executions(id),
              state TEXT NOT NULL, exit_code INTEGER, log TEXT NOT NULL DEFAULT '',
              started_at REAL, finished_at REAL);
            CREATE TABLE IF NOT EXISTS artifacts(
              id TEXT PRIMARY KEY, execution_id TEXT NOT NULL REFERENCES infra_executions(id),
              name TEXT NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL, sha256 TEXT NOT NULL,
              created_at REAL NOT NULL, UNIQUE(execution_id,name));
            CREATE TABLE IF NOT EXISTS events(
              seq INTEGER PRIMARY KEY AUTOINCREMENT, execution_id TEXT NOT NULL REFERENCES infra_executions(id),
              kind TEXT NOT NULL, detail TEXT NOT NULL, created_at REAL NOT NULL);
            CREATE INDEX IF NOT EXISTS events_execution ON events(execution_id,seq);
            CREATE INDEX IF NOT EXISTS leases_state ON runtime_leases(state);
            """)
            from .agent_domain import SCHEMA
            con.executescript(SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(2)')
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(3)')
            from .capabilities import SCHEMA as CAPABILITY_SCHEMA
            con.executescript(CAPABILITY_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(4)')
            from .external_capabilities import SCHEMA as EXTERNAL_SCHEMA
            con.executescript(EXTERNAL_SCHEMA)
            from .sessions import SCHEMA as SESSION_SCHEMA
            con.executescript(SESSION_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(5)')
            from .products import SCHEMA as PRODUCT_SCHEMA
            con.executescript(PRODUCT_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(6)')
            from .conversations import SCHEMA as CONVERSATION_SCHEMA
            con.executescript(CONVERSATION_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(7)')
            from .drafts import SCHEMA as DRAFT_SCHEMA
            con.executescript(DRAFT_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(8)')
            from .lifecycle import SCHEMA as LIFECYCLE_SCHEMA
            con.executescript(LIFECYCLE_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(9)')
            from .infra_registry import SCHEMA as INFRA_REGISTRY_SCHEMA
            con.executescript(INFRA_REGISTRY_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(10)')
            from .infra_control import SCHEMA as INFRA_CONTROL_SCHEMA
            con.executescript(INFRA_CONTROL_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(11)')
            from .health_monitor import SCHEMA as HEALTH_SCHEMA
            con.executescript(HEALTH_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(12)')
            from .harness_bindings import SCHEMA as HARNESS_BINDING_SCHEMA
            con.executescript(HARNESS_BINDING_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(13)')
            from .resource_ledger import SCHEMA as RESOURCE_LEDGER_SCHEMA
            con.executescript(RESOURCE_LEDGER_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(14)')
            from .managed_resources import SCHEMA as MANAGED_RESOURCE_SCHEMA
            con.executescript(MANAGED_RESOURCE_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(15)')
            from .managed_tools import SCHEMA as MANAGED_TOOL_SCHEMA
            con.executescript(MANAGED_TOOL_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(16)')
            from .long_memory import SCHEMA as LONG_MEMORY_SCHEMA
            con.executescript(LONG_MEMORY_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(17)')
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(18)')
            from .harness_definitions import SCHEMA as HARNESS_DEFINITIONS_SCHEMA
            con.executescript(HARNESS_DEFINITIONS_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(19)')
            from .deployments import SCHEMA as DEPLOYMENTS_SCHEMA
            con.executescript(DEPLOYMENTS_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(20)')
            from .skills import SCHEMA as SKILLS_SCHEMA
            con.executescript(SKILLS_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(21)')
            from .knowledge import SCHEMA as KNOWLEDGE_SCHEMA
            con.executescript(KNOWLEDGE_SCHEMA)
            con.execute('INSERT OR IGNORE INTO schema_version VALUES(22)')
            con.commit()

    def seed_users(self, entries):
        with self.tx() as con:
            for uid, info in entries.items():
                if len(info["token"]) < 32 or info["role"] not in {"user", "admin"}:
                    raise ValueError("Invalid credentials configuration")
                digest = hashlib.sha256(info["token"].encode()).hexdigest()
                con.execute("INSERT INTO users VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET role=excluded.role,token_hash=excluded.token_hash",
                            (uid, info["role"], digest))
                from .products import PERMISSIONS
                grants = info.get('grants', ['model:deepseek-anthropic-v1'] if uid == 'user-a' else [])
                if not isinstance(grants, list) or not set(grants) <= PERMISSIONS:
                    raise ValueError('Invalid owner grants')
                con.execute('DELETE FROM owner_grants WHERE owner=?', (uid,))
                con.executemany('INSERT INTO owner_grants VALUES(?,?)', [(uid, grant) for grant in set(grants)])

    def query(self, sql, params=()):
        with contextlib.closing(sqlite3.connect(self.path, timeout=10)) as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute(sql, params).fetchall()]

    @staticmethod
    def event(con, eid, kind, detail=""):
        con.execute("INSERT INTO events(execution_id,kind,detail,created_at) VALUES(?,?,?,?)",
                    (eid, kind, detail[:2000], time.time()))

    def submit(self, uid, request, key):
        with self.tx() as con:
            return self.submit_in_tx(con, uid, request, key)

    def submit_in_tx(self, con, uid, request, key):
        # Preserve pre-P4 idempotency hashes when the new constraint is its default.
        canonical = {k: v for k, v in request.items() if k != 'required_isolation' or v != 'any'}
        body = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(body.encode()).hexdigest()
        old = con.execute("SELECT id,request_hash FROM infra_executions WHERE user_id=? AND idem_key=?", (uid, key)).fetchone()
        if old:
            if old["request_hash"] != digest:
                raise Conflict("Idempotency key reused with a different request")
            return old["id"]
        eid = "exe-" + uuid.uuid4().hex
        now = time.time()
        from .planner import plan
        from .infra_control import bind_plan
        from .planner import PlanningError
        try:
            selected_plan = bind_plan(con, plan(request))
            if request.get('_harness_main'):
                main = request['_harness_main']
                if main['provider_id'] != selected_plan.get('registry_provider_id') or main['template_id'] != selected_plan.get('registry_template_id'):
                    raise Conflict('Pinned Harness main template is not selected')
        except (Conflict, ValueError) as error:
            raise PlanningError(str(error)) from None
        stored = {**request, "_plan": selected_plan}
        con.execute("INSERT INTO infra_executions(id,user_id,idem_key,request_hash,request_json,state,created_at,updated_at) VALUES(?,?,?,?,?,'QUEUED',?,?)",
                    (eid, uid, key, digest, json.dumps(stored, sort_keys=True), now, now))
        self.event(con, eid, "QUEUED", stored["_plan"]["selection_reason"])
        self.event(con, eid, "PLAN_SELECTED", json.dumps(stored["_plan"], ensure_ascii=False))
        from .planner import budget
        selected = stored['_plan']
        reason = self.admission_reason(con, uid, selected['cpu'], selected['memory_mb'], selected['runtime_kind'], budget())
        if reason:
            self.event(con, eid, 'QUEUE_BLOCKED', reason)
        return eid


    def cancel(self, eid):
        with self.tx() as con:
            self.cancel_in_tx(con,eid)

    def cancel_in_tx(self,con,eid):
        row=con.execute('SELECT state,cancel_requested FROM infra_executions WHERE id=?',(eid,)).fetchone()
        if not row or row['state'] in TERMINAL or row['cancel_requested']:return
        state='CANCELED' if row['state']=='QUEUED' else row['state']
        con.execute('UPDATE infra_executions SET cancel_requested=1,state=?,updated_at=? WHERE id=?',(state,time.time(),eid))
        self.event(con,eid,'CANCEL_REQUESTED')

    def transition(self, eid, state, error=None):
        with self.tx() as con:
            old = con.execute("SELECT state,cancel_requested FROM infra_executions WHERE id=?", (eid,)).fetchone()
            if old["state"] in TERMINAL:
                return
            # 已持久化的取消优先于尚未提交的成功结果。
            if state in TERMINAL and old["cancel_requested"]:
                state, error = "CANCELED", "USER_CANCELED"
            con.execute("UPDATE infra_executions SET state=?,error=?,updated_at=? WHERE id=?", (state, error, time.time(), eid))
            self.event(con, eid, state, error or "")

    def admit(self):
        with self.tx() as con:
            row = con.execute("SELECT * FROM infra_executions WHERE state='QUEUED' AND cancel_requested=0 ORDER BY created_at,id LIMIT 1").fetchone()
            if not row:
                return None
            eid = row["id"]
            request = json.loads(row["request_json"])
            plan = request.get("_plan", {})
            kind = plan.get("runtime_kind", request.get("runtime_kind", "container"))
            cpu, memory = plan.get("cpu", 1), plan.get("memory_mb", 512)
            from .planner import budget, disabled_backends
            limits = budget()
            if kind in disabled_backends():
                con.execute("UPDATE infra_executions SET state='FAILED',error='PROVIDER_DISABLED',updated_at=? WHERE id=?", (time.time(), eid))
                self.event(con, eid, 'FAILED', 'PROVIDER_DISABLED; pinned plan was not rerouted')
                return None
            from .infra_control import bind_plan
            try:
                verified_plan = bind_plan(con, plan)
            except (Conflict, ValueError):
                con.execute("UPDATE infra_executions SET state='FAILED',error='INFRASTRUCTURE_UNAVAILABLE',updated_at=? WHERE id=?", (time.time(), eid))
                self.event(con, eid, 'FAILED', 'INFRASTRUCTURE_UNAVAILABLE; pinned plan was not rerouted')
                return None
            if verified_plan != plan:
                request['_plan'] = verified_plan
                con.execute('UPDATE infra_executions SET request_json=? WHERE id=?', (json.dumps(request, sort_keys=True), eid))
                row = con.execute('SELECT * FROM infra_executions WHERE id=?', (eid,)).fetchone()
            from .harness_bindings import execution_bundle
            from .products import Denied
            try:
                execution_bundle(con, row)
            except (Conflict, ValueError, Denied):
                con.execute("UPDATE infra_executions SET state='FAILED',error='HARNESS_BINDING_UNAVAILABLE',updated_at=? WHERE id=?", (time.time(), eid))
                self.event(con, eid, 'FAILED', 'HARNESS_BINDING_UNAVAILABLE')
                return None
            if kind == 'container' and request.get('task_kind') == 'byo_agent':
                from .container_trust import enforce_execution
                from .dependencies import ProvisionAbort
                try:
                    enforce_execution(dict(row))
                except ProvisionAbort:
                    con.execute("UPDATE infra_executions SET state='FAILED',error='CONTAINER_TRUST_REVOKED',updated_at=? WHERE id=?", (time.time(),eid))
                    self.event(con,eid,'FAILED','CONTAINER_TRUST_REVOKED')
                    return None
            reason = self.admission_reason(con, row['user_id'], cpu, memory, kind, limits)
            if reason:
                latest = con.execute("SELECT kind,detail FROM events WHERE execution_id=? ORDER BY seq DESC LIMIT 1", (eid,)).fetchone()
                if not latest or latest['kind'] != 'QUEUE_BLOCKED' or latest['detail'] != reason:
                    self.event(con, eid, 'QUEUE_BLOCKED', reason)
                return None
            lease = {"id": "lease-" + uuid.uuid4().hex, "execution_id": eid,
                     "instance_name": "agentone-" + eid, "expires_at": time.time() + 600, "provider": kind}
            con.execute("INSERT INTO runtime_leases(id,execution_id,provider,instance_name,state,expires_at,cpu,memory_mb) VALUES(?,?,?,?,'ALLOCATING',?,?,?)",
                        (lease["id"], eid, kind, lease["instance_name"], lease["expires_at"], cpu, memory))
            con.execute("UPDATE infra_executions SET state='PROVISIONING',updated_at=? WHERE id=?", (time.time(), eid))
            con.execute("INSERT INTO runtime_jobs(id,execution_id,state) VALUES(?,?,'QUEUED')", ("job-" + uuid.uuid4().hex, eid))
            self.event(con, eid, "PROVISIONING", f"预留 {cpu} CPU / {memory} MiB；全局容量 1")
            return dict(row), lease

    @staticmethod
    def reservations(con):
        return con.execute("""SELECT l.execution_id,l.provider,l.cpu,l.memory_mb,l.state,e.user_id
          FROM runtime_leases l JOIN infra_executions e ON e.id=l.execution_id WHERE l.state!='RELEASED'
          UNION ALL SELECT l.execution_id,l.runtime_kind AS provider,l.cpu,l.memory_mb,l.state,e.user_id
          FROM capability_resource_leases l JOIN infra_executions e ON e.id=l.execution_id WHERE l.state!='RELEASED'""").fetchall()

    @staticmethod
    def admission_reason(con, uid, cpu, memory, kind, limits, execution_id=None):
        active = Store.reservations(con)
        others = [x for x in active if x['execution_id'] != execution_id]
        reason = None
        if cpu > limits['cpu'] or memory > limits['memory_mb']:
            reason = 'PLAN_EXCEEDS_TASK_BUDGET'
        elif len({x['execution_id'] for x in others}) >= limits['max_active']:
            reason = 'GLOBAL_CAPACITY'
        elif sum(x['cpu'] for x in active) + cpu > limits['cpu'] or sum(x['memory_mb'] for x in active) + memory > limits['memory_mb']:
            reason = 'RESOURCE_BUDGET'
        elif len({x['execution_id'] for x in others if x['user_id'] == uid}) >= limits['per_user']:
            reason = 'USER_CAPACITY'
        elif len({x['execution_id'] for x in others if x['provider'] == kind}) >= limits['per_backend']:
            reason = 'PROVIDER_CAPACITY'
        return reason

    def capacity(self):
        from .planner import budget
        with self.tx() as con:
            rows = self.reservations(con)
            return {'budget': budget(), 'reserved': {'active': len(rows), 'cpu': sum(x['cpu'] for x in rows),
                    'memory_mb': sum(x['memory_mb'] for x in rows)},
                    'cleanup_failed': sum(x['state'] == 'CLEANUP_FAILED' for x in rows),
                    'by_provider': {k: sum(x['provider'] == k for x in rows) for k in ('container','microvm','vm')}}

    def set_lease(self, lid, state, instance_id=None, reason=None, error=None):
        with self.tx() as con:
            con.execute("UPDATE runtime_leases SET state=?,backend_instance_id=COALESCE(?,backend_instance_id),release_reason=COALESCE(?,release_reason),cleanup_error=? WHERE id=?",
                        (state, instance_id, reason, error, lid))
            eid = con.execute("SELECT execution_id FROM runtime_leases WHERE id=?", (lid,)).fetchone()[0]
            self.event(con, eid, "LEASE_" + state, error or reason or "")

    def job(self, eid, state, code=None, log=""):
        with self.tx() as con:
            con.execute("UPDATE runtime_jobs SET state=?,exit_code=?,log=?,started_at=COALESCE(started_at,?),finished_at=? WHERE execution_id=?",
                        (state, code, log[:65536], time.time(), None if state == "RUNNING" else time.time(), eid))

    def artifact(self, eid, name, data):
        if name not in {"summary.json", "report.md"} or len(data) > 512 * 1024:
            raise ValueError("Invalid artifact")
        folder = self.root / "artifacts" / eid
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        temporary = folder / (name + ".tmp")
        temporary.write_bytes(data)
        temporary.replace(target)
        with self.tx() as con:
            con.execute("INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)", ("art-" + uuid.uuid4().hex, eid, name,
                        str(target.relative_to(self.root)), len(data), hashlib.sha256(data).hexdigest(), time.time()))
