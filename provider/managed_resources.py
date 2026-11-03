"""Trusted allocation coordinator; no guest transport or concrete adapter enabled."""
import json
import time

from .db import Conflict
from .harness_contract import digest
from .harness_bindings import execution_bundle
from .infra_registry import InfraRegistry
from .products import Denied, TransactionStore
from .resource_ledger import ResourceLedger

SCHEMA = '''
CREATE TABLE IF NOT EXISTS managed_resource_calls(
 execution_id TEXT NOT NULL REFERENCES infra_executions(id),seq INTEGER NOT NULL,
 request_hash TEXT NOT NULL,capability_id TEXT NOT NULL,
 resource_id TEXT NOT NULL REFERENCES capability_resource_leases(id),
 status TEXT NOT NULL CHECK(status IN ('PENDING','READY','UNKNOWN')),created_at REAL NOT NULL,
 PRIMARY KEY(execution_id,seq));
'''


class ManagedResources:
    def __init__(self, store, adapters=None):
        self.store = store
        self.adapters = adapters or {}

    @staticmethod
    def authorized(con, eid, lid, kind):
        ResourceLedger.parent(con, eid, lid)
        execution = con.execute('SELECT * FROM infra_executions WHERE id=?', (eid,)).fetchone()
        from .container_trust import enforce_execution
        enforce_execution(dict(execution))
        bundle = execution_bundle(con, execution)
        managed = bundle.get('managed') if bundle else None
        if not managed or kind not in managed['bindings']:
            raise Denied('Managed capability is not in this publication')
        return managed, managed['bindings'][kind]

    @staticmethod
    def response(seq, resource):
        if resource['state'] == 'READY':
            return {'seq': seq, 'ok': True, 'resource_id': resource['id'], 'state': 'READY'}
        return {'seq': seq, 'ok': False, 'error': 'RESULT_UNKNOWN' if resource['state'] in ('CREATING','UNKNOWN') else 'RESOURCE_UNAVAILABLE'}

    def acquire(self, eid, lid, request):
        from .capability_limits import limits
        policy = limits(self.store, eid)
        if type(request) is not dict or set(request) != {'seq', 'capability_id'} or type(request['seq']) is not int or not 1 <= request['seq'] <= policy.calls or request['capability_id'] not in ('browser','code_execution'):
            raise ValueError('Invalid managed allocation request')
        seq, kind = request['seq'], request['capability_id']
        request_hash = digest(request)
        with self.store.tx() as con:
            managed, binding = self.authorized(con, eid, lid, kind)
            template = InfraRegistry.template(con, binding['template_id'])
            adapter = self.adapters.get((binding['implementation_id'], template['runtime_kind']))
            if adapter is None or getattr(adapter, 'implementation_sha256', None) != binding['implementation']['adapter_sha256']:
                raise Conflict('Managed allocator adapter unavailable')
            for table in ('capability_calls','external_calls','managed_tool_calls'):
                if con.execute('SELECT 1 FROM '+table+' WHERE execution_id=? AND seq=?', (eid, seq)).fetchone():
                    raise Conflict('Capability sequence reused across kinds')
            old = con.execute('SELECT * FROM managed_resource_calls WHERE execution_id=? AND seq=?', (eid, seq)).fetchone()
            if old:
                if old['request_hash'] != request_hash:
                    raise Conflict('Capability sequence reused with different request')
                return self.response(seq, ResourceLedger.resource(con, old['resource_id']))
            from .external_capabilities import last_sequence
            if seq != last_sequence(con, eid) + 1:
                raise Conflict('Capability sequence must be contiguous')
            if con.execute("SELECT 1 FROM external_calls WHERE execution_id=? AND status='PENDING'", (eid,)).fetchone() or con.execute("SELECT 1 FROM managed_resource_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')", (eid,)).fetchone():
                raise Conflict('Previous capability result is unresolved')
            if con.execute("SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')", (eid,)).fetchone():
                raise Conflict('Previous capability result is unresolved')
            view = TransactionStore(con, self.store)
            ledger = ResourceLedger(view)
            ledger.configure(eid, lid, **managed['budget'])
            prior = con.execute('SELECT resource_id FROM managed_resource_calls WHERE execution_id=? AND capability_id=? LIMIT 1', (eid, kind)).fetchone()
            if prior:
                resource = ledger.resource(con, prior['resource_id'])
                if resource['state'] != 'READY':
                    raise Conflict('Managed resource cannot be recreated in this execution')
                con.execute("INSERT INTO managed_resource_calls VALUES(?,?,?,?,?,'READY',?)", (eid, seq, request_hash, kind, resource['id'], time.time()))
                return self.response(seq, resource)
            resource = ledger.reserve(eid, 'managed:' + kind, binding['template_id'])
            resource = ledger.claim_create(resource['id'])
            con.execute("INSERT INTO managed_resource_calls VALUES(?,?,?,?,?,'PENDING',?)", (eid, seq, request_hash, kind, resource['id'], time.time()))
        # No DB lock held across the adapter's bounded create operation.
        instance_id = None
        try:
            receipt = adapter.create(resource | {'template': template} | ({'browser_policy':binding['browser_policy']} if 'browser_policy' in binding else {}))
            if type(receipt) is not dict or set(receipt) != {'backend_instance_id'}:
                raise ValueError('Invalid create receipt')
            instance_id = receipt['backend_instance_id']
            # Identity syntax is validated by the ledger, inside the final transaction.
        except Exception:
            pass
        with self.store.tx() as con:
            ledger = ResourceLedger(TransactionStore(con, self.store))
            try:
                if instance_id is None:
                    raise ValueError('Creation unresolved')
                resource = ledger.observe(resource['id'], 'exists', instance_id)
            except (ValueError, Conflict):
                resource = ledger.observe(resource['id'], 'unknown')
            status = 'READY' if resource['state'] == 'READY' else 'UNKNOWN'
            con.execute('UPDATE managed_resource_calls SET status=? WHERE execution_id=? AND seq=?', (status, eid, seq))
            self.store.event(con, eid, 'MANAGED_ALLOCATION', json.dumps({'seq':seq,'capability_id':kind,'resource_id':resource['id'],'status':status}))
            try:
                self.authorized(con, eid, lid, kind)
            except (Denied, Conflict, ValueError):
                return {'seq':seq,'ok':False,'error':'AUTHORIZATION_CHANGED'}
            return self.response(seq, resource)
