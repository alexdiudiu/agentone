"""Host-only execution resource intents. No allocator or guest-facing authority."""
import hashlib
import re
import time
import uuid

from .agent_domain import Missing, Quota, packed
from .db import Conflict
from .infra_control import fresh
from .infra_registry import InfraRegistry

SCHEMA = '''
CREATE TABLE IF NOT EXISTS execution_resource_budgets(
 execution_id TEXT PRIMARY KEY REFERENCES infra_executions(id),
 parent_lease_id TEXT UNIQUE NOT NULL REFERENCES runtime_leases(id),
 cpu INTEGER NOT NULL CHECK(cpu>0),memory_mb INTEGER NOT NULL CHECK(memory_mb>0),
 max_children INTEGER NOT NULL CHECK(max_children>0));
CREATE TABLE IF NOT EXISTS capability_resource_leases(
 id TEXT PRIMARY KEY,execution_id TEXT NOT NULL REFERENCES execution_resource_budgets(execution_id),
 request_key TEXT NOT NULL,request_hash TEXT NOT NULL,
 provider_id TEXT NOT NULL REFERENCES infra_providers(id),
 template_id TEXT NOT NULL REFERENCES infra_template_versions(id),
 runtime_kind TEXT NOT NULL,purpose TEXT NOT NULL,
 instance_name TEXT UNIQUE NOT NULL,backend_instance_id TEXT,
 cpu INTEGER NOT NULL,memory_mb INTEGER NOT NULL,expires_at REAL NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('INTENT','CREATING','UNKNOWN','READY','RELEASING','CLEANUP_FAILED','RELEASED')),
 created_at REAL NOT NULL,updated_at REAL NOT NULL,
 UNIQUE(execution_id,request_key));
CREATE INDEX IF NOT EXISTS capability_resources_execution ON capability_resource_leases(execution_id,state);
'''


class ResourceLedger:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def parent(con, execution_id, lease_id):
        row = con.execute('SELECT e.state AS execution_state,e.cancel_requested,l.* FROM infra_executions e JOIN runtime_leases l ON l.execution_id=e.id WHERE e.id=? AND l.id=?',
                          (execution_id, lease_id)).fetchone()
        if row is None:
            raise Missing('Parent execution lease not found')
        if row['execution_state'] != 'RUNNING' or row['cancel_requested'] or row['state'] != 'READY' or row['expires_at'] <= time.time():
            raise Conflict('Parent execution is not accepting resources')
        return dict(row)

    @staticmethod
    def template(con, ref):
        template = InfraRegistry.template(con, ref)
        provider = InfraRegistry.provider(con, template['provider_id'])
        if template['purpose'] not in ('browser', 'code') or template['state'] != 'READY' or provider['state'] != 'ACTIVE':
            raise Conflict('Capability template is not accepting resources')
        fresh(con, provider)
        return template

    def configure(self, execution_id, parent_lease_id, *, cpu, memory_mb, max_children):
        # Host limits are deliberately bounded; no public API supplies this policy.
        for value, maximum in ((cpu, 64), (memory_mb, 262144), (max_children, 8)):
            if type(value) is not int or not 1 <= value <= maximum:
                raise ValueError('Invalid execution resource budget')
        with self.store.tx() as con:
            parent = self.parent(con, execution_id, parent_lease_id)
            if cpu < parent['cpu'] or memory_mb < parent['memory_mb']:
                raise ValueError('Budget must include the main environment')
            values = (execution_id, parent_lease_id, cpu, memory_mb, max_children)
            old = con.execute('SELECT * FROM execution_resource_budgets WHERE execution_id=?', (execution_id,)).fetchone()
            if old and tuple(old) != values:
                raise Conflict('Execution resource budget is immutable')
            con.execute('INSERT OR IGNORE INTO execution_resource_budgets VALUES(?,?,?,?,?)', values)

    @staticmethod
    def resource(con, ref):
        row = con.execute('SELECT * FROM capability_resource_leases WHERE id=?', (ref,)).fetchone()
        if row is None:
            raise Missing('Capability resource not found')
        return dict(row)

    @staticmethod
    def template_digest(template):
        payload = {k: template[k] for k in ('id', 'provider_id', 'runtime_kind', 'purpose', 'cpu', 'memory_mb', 'image_digest', 'profile_ref', 'network_policy')}
        return hashlib.sha256(packed(payload).encode()).hexdigest()

    @staticmethod
    def accepting(con, resource):
        budget = con.execute('SELECT * FROM execution_resource_budgets WHERE execution_id=?', (resource['execution_id'],)).fetchone()
        ResourceLedger.parent(con, resource['execution_id'], budget['parent_lease_id'])
        template = ResourceLedger.template(con, resource['template_id'])
        if ResourceLedger.template_digest(template) != resource['request_hash']:
            raise Conflict('Pinned capability template content changed')
        if resource['expires_at'] <= time.time():
            raise Conflict('Capability resource expired')

    def reserve(self, execution_id, request_key, template_id):
        if type(request_key) is not str or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', request_key):
            raise ValueError('Invalid resource request key')
        with self.store.tx() as con:
            budget = con.execute('SELECT * FROM execution_resource_budgets WHERE execution_id=?', (execution_id,)).fetchone()
            if budget is None:
                raise Missing('Execution resource budget not configured')
            parent = self.parent(con, execution_id, budget['parent_lease_id'])
            template = self.template(con, template_id)
            digest = self.template_digest(template)
            old = con.execute('SELECT * FROM capability_resource_leases WHERE execution_id=? AND request_key=?', (execution_id, request_key)).fetchone()
            if old:
                if old['request_hash'] != digest:
                    raise Conflict('Resource request key reused with different template')
                return dict(old)
            used = con.execute("SELECT count(*),coalesce(sum(cpu),0),coalesce(sum(memory_mb),0) FROM capability_resource_leases WHERE execution_id=? AND state!='RELEASED'", (execution_id,)).fetchone()
            if used[0] >= budget['max_children'] or parent['cpu'] + used[1] + template['cpu'] > budget['cpu'] or parent['memory_mb'] + used[2] + template['memory_mb'] > budget['memory_mb']:
                raise Quota('Execution main and capability resource budget exceeded')
            from .planner import budget as platform_budget, disabled_backends
            owner = con.execute('SELECT user_id FROM infra_executions WHERE id=?', (execution_id,)).fetchone()[0]
            if template['runtime_kind'] in disabled_backends():
                raise Conflict('Capability backend disabled')
            reason = self.store.admission_reason(con, owner, template['cpu'], template['memory_mb'], template['runtime_kind'], platform_budget(), execution_id)
            if reason:
                raise Quota(reason)
            ref = 'caplease-' + uuid.uuid4().hex
            now = time.time()
            con.execute("INSERT INTO capability_resource_leases VALUES(?,?,?,?,?,?,?,?,?,NULL,?,?,?,'INTENT',?,?)",
                        (ref, execution_id, request_key, digest, template['provider_id'], template_id,
                         template['runtime_kind'], template['purpose'], 'aone-cap-' + ref[9:],
                         template['cpu'], template['memory_mb'], parent['expires_at'], now, now))
            return self.resource(con, ref)

    def claim_create(self, ref):
        with self.store.tx() as con:
            row = self.resource(con, ref)
            self.accepting(con, row)
            from .planner import disabled_backends
            if row['runtime_kind'] in disabled_backends():
                raise Conflict('Capability backend disabled')
            if row['state'] != 'INTENT':
                raise Conflict('Creation already claimed; reconcile by instance name')
            con.execute("UPDATE capability_resource_leases SET state='CREATING',updated_at=? WHERE id=?", (time.time(), ref))
            return self.resource(con, ref)

    def observe(self, ref, outcome, backend_instance_id=None, *, creation_settled=False):
        """Trusted adapter observation; absence must be confirmed, never inferred."""
        if outcome not in ('exists', 'absent', 'unknown'):
            raise ValueError('Invalid resource observation')
        if outcome == 'exists' and (type(backend_instance_id) is not str or not re.fullmatch(r'[A-Za-z0-9_.:/-]{1,256}', backend_instance_id)):
            raise ValueError('Invalid backend instance identity')
        if outcome != 'exists' and backend_instance_id is not None:
            raise ValueError('Unexpected backend instance identity')
        with self.store.tx() as con:
            row = self.resource(con, ref)
            if outcome == 'absent' and row['state'] not in ('INTENT', 'RELEASED') and creation_settled is not True:
                raise Conflict('Absence cannot release capacity while creation may still complete')
            if row['state'] == 'RELEASED':
                if outcome == 'absent':
                    return row
                raise Conflict('Released resource cannot be resurrected')
            if outcome == 'exists':
                if row['state'] == 'INTENT':
                    raise Conflict('Unclaimed intent cannot have a created instance')
                if row['backend_instance_id'] and row['backend_instance_id'] != backend_instance_id:
                    raise Conflict('Backend instance identity changed')
                state = row['state'] if row['state'] in ('RELEASING', 'CLEANUP_FAILED') else 'READY'
            elif outcome == 'absent':
                state = 'RELEASED'
            else:
                if row['state'] == 'INTENT':
                    raise Conflict('Unclaimed intent does not need creation reconciliation')
                state = 'CLEANUP_FAILED' if row['state'] in ('RELEASING', 'CLEANUP_FAILED') else 'UNKNOWN'
            con.execute('UPDATE capability_resource_leases SET state=?,backend_instance_id=coalesce(?,backend_instance_id),updated_at=? WHERE id=?',
                        (state, backend_instance_id, time.time(), ref))
            return self.resource(con, ref)

    def begin_release(self, ref):
        with self.store.tx() as con:
            row = self.resource(con, ref)
            if row['state'] != 'RELEASED':
                state = 'RELEASED' if row['state'] == 'INTENT' else 'RELEASING'
                con.execute('UPDATE capability_resource_leases SET state=?,updated_at=? WHERE id=?', (state, time.time(), ref))
            return self.resource(con, ref)

    def pending(self, execution_id=None):
        query = "SELECT * FROM capability_resource_leases WHERE state!='RELEASED'"
        return self.store.query(query + (' AND execution_id=?' if execution_id else '') + ' ORDER BY created_at,id', (execution_id,) if execution_id else ())
