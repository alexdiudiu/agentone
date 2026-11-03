"""Execution-scoped Memory; guest requests never choose identity or namespace."""
import hashlib
import json
import re
import time
import uuid

from .agent_domain import AgentDomain, Missing, Quota, packed
from .db import Conflict

SCHEMA = '''
CREATE TABLE IF NOT EXISTS memory_namespaces(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,state TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS memory_documents(namespace_id TEXT NOT NULL REFERENCES memory_namespaces(id),key TEXT NOT NULL,value_json TEXT NOT NULL,PRIMARY KEY(namespace_id,key));
CREATE TABLE IF NOT EXISTS memory_bindings(revision_id TEXT PRIMARY KEY REFERENCES agent_service_revisions(id),namespace_id TEXT NOT NULL REFERENCES memory_namespaces(id),operations_json TEXT NOT NULL,policy_sha256 TEXT NOT NULL,state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS capability_calls(execution_id TEXT NOT NULL REFERENCES infra_executions(id),seq INTEGER NOT NULL,request_hash TEXT NOT NULL,namespace_id TEXT NOT NULL REFERENCES memory_namespaces(id),op TEXT NOT NULL,status TEXT NOT NULL,response_json TEXT NOT NULL,created_at REAL NOT NULL,PRIMARY KEY(execution_id,seq));
CREATE INDEX IF NOT EXISTS capability_namespace ON capability_calls(namespace_id,created_at);
CREATE INDEX IF NOT EXISTS memory_owner ON memory_namespaces(owner,state);
'''
OPERATIONS = {'get', 'put', 'delete'}


class Capabilities:
    def __init__(self, store):
        self.store = store

    def create(self, owner, name):
        with self.store.tx() as con:
            AgentDomain.quota(con, 'memory_namespaces', owner, 8, active=True)
            ref = 'mem-' + uuid.uuid4().hex
            con.execute("INSERT INTO memory_namespaces VALUES(?,?,?,'ACTIVE',?)", (ref, owner, name, time.time()))
            return AgentDomain.owned(con, 'memory_namespaces', ref, owner, live=True)

    def get(self, owner, ref):
        with self.store.tx() as con:
            value = AgentDomain.owned(con, 'memory_namespaces', ref, owner, live=True)
            count, size = con.execute('SELECT count(*),coalesce(sum(length(CAST(value_json AS BLOB))),0) FROM memory_documents WHERE namespace_id=?', (ref,)).fetchone()
            value.update(document_count=count, bytes=size)
            return value

    def delete(self, owner, ref):
        with self.store.tx() as con:
            AgentDomain.owned(con, 'memory_namespaces', ref, owner, live=True)
            con.execute('DELETE FROM memory_documents WHERE namespace_id=?', (ref,))
            con.execute("UPDATE capability_calls SET response_json='' WHERE namespace_id=?", (ref,))
            con.execute("UPDATE memory_namespaces SET state='DELETED' WHERE id=?", (ref,))
            con.execute("UPDATE memory_bindings SET state='REVOKED' WHERE namespace_id=?", (ref,))
            return {'deleted': True}

    @staticmethod
    def bind(con, owner, revision, binding):
        if set(binding) != {'namespace_id', 'operations'}:
            raise ValueError('Invalid memory binding')
        AgentDomain.owned(con, 'memory_namespaces', binding['namespace_id'], owner, live=True)
        ops = binding['operations']
        if not isinstance(ops, list) or not ops or len(ops) != len(set(ops)) or not set(ops) <= OPERATIONS:
            raise ValueError('Invalid memory operations')
        ops = sorted(ops)
        policy = {'namespace_id': binding['namespace_id'], 'operations': ops}
        digest = hashlib.sha256(packed(policy).encode()).hexdigest()
        con.execute("INSERT INTO memory_bindings VALUES(?,?,?,?,'ACTIVE')", (revision, binding['namespace_id'], packed(ops), digest))

    @staticmethod
    def binding(con, revision):
        row = con.execute('SELECT * FROM memory_bindings WHERE revision_id=?', (revision,)).fetchone()
        if row is None:
            return None
        return {'namespace_id': row['namespace_id'], 'operations': json.loads(row['operations_json']), 'policy_sha256': row['policy_sha256']}

    def revoke(self, owner, revision):
        with self.store.tx() as con:
            AgentDomain.owned(con, 'agent_service_revisions', revision, owner)
            changed = con.execute("UPDATE memory_bindings SET state='REVOKED' WHERE revision_id=?", (revision,)).rowcount
            if not changed:
                raise Missing('Memory binding not found')
            return {'revoked': True}

    def events(self, owner, namespace, after=0):
        with self.store.tx() as con:
            AgentDomain.owned(con, 'memory_namespaces', namespace, owner)
            return [dict(x) for x in con.execute('SELECT rowid AS cursor,execution_id,seq,op,status,created_at FROM capability_calls WHERE namespace_id=? AND rowid>? ORDER BY rowid LIMIT 100', (namespace, after))]

    def call(self, execution_id, lease_id, request):
        """Commit operation + replay result atomically. Raise on hostile transport framing."""
        from .capability_limits import limits
        policy = limits(self.store, execution_id)
        if not isinstance(request, dict) or set(request) - {'seq', 'op', 'key', 'value'} or not {'seq', 'op', 'key'} <= set(request):
            raise ValueError('Invalid capability fields')
        seq, op, key = request['seq'], request['op'], request['key']
        if type(seq) is not int or not 1 <= seq <= policy.calls:
            raise ValueError('Capability sequence exceeds limit')
        if not isinstance(op, str) or op not in OPERATIONS:
            raise ValueError('Unknown capability operation')
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}', key):
            raise ValueError('Invalid memory key')
        if ('value' in request) != (op == 'put'):
            raise ValueError('Invalid memory value fields')
        text = packed(request, 4096)
        value = packed(request.get('value'), 1024)
        digest = hashlib.sha256(text.encode()).hexdigest()
        with self.store.tx() as con:
            execution = con.execute('SELECT * FROM infra_executions WHERE id=?', (execution_id,)).fetchone()
            lease = con.execute('SELECT * FROM runtime_leases WHERE id=? AND execution_id=?', (lease_id, execution_id)).fetchone()
            if not execution or execution['state'] != 'RUNNING' or execution['cancel_requested'] or not lease or lease['state'] != 'READY' or lease['expires_at'] <= time.time():
                raise Conflict('Execution no longer authorized')
            from .container_trust import enforce_execution
            enforce_execution(dict(execution))
            refs = json.loads(execution['request_json']).get('_agent', {})
            from .harness_bindings import execution_bundle
            from .products import Denied
            harness_denied=None
            try:execution_bundle(con,execution)
            except Denied:harness_denied='HARNESS_PERMISSION_REVOKED'
            except (Conflict,ValueError):harness_denied='HARNESS_BINDING_UNAVAILABLE'
            if policy.version==2:
                from .products import require
                require(con,execution['user_id'],'invoke')
            binding = con.execute('SELECT * FROM memory_bindings WHERE revision_id=?', (refs.get('service_revision_id'),)).fetchone()
            pinned = refs.get('memory_binding')
            if not binding or pinned != self.binding(con, refs.get('service_revision_id')):
                raise ValueError('Execution memory binding mismatch')
            namespace = AgentDomain.owned(con, 'memory_namespaces', binding['namespace_id'], execution['user_id'])
            previous = con.execute('SELECT * FROM capability_calls WHERE execution_id=? AND seq=?', (execution_id, seq)).fetchone()
            if previous and previous['request_hash'] != digest:
                raise Conflict('Capability sequence reused with different request')
            # Revocation/deletion prevents returning a cached private value too.
            denied = harness_denied or ('NAMESPACE_DELETED' if namespace['state'] != 'ACTIVE' else
                      'BINDING_REVOKED' if binding['state'] != 'ACTIVE' else None)
            if previous:
                return {'seq': seq, 'ok': False, 'error': denied} if denied else json.loads(previous['response_json'])
            from .external_capabilities import last_sequence
            if con.execute('SELECT 1 FROM external_calls WHERE execution_id=? AND seq=?',(execution_id,seq)).fetchone():
                raise Conflict('Capability sequence reused across kinds')
            if con.execute('SELECT 1 FROM managed_resource_calls WHERE execution_id=? AND seq=?',(execution_id,seq)).fetchone():
                raise Conflict('Capability sequence reused across kinds')
            if con.execute('SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND seq=?',(execution_id,seq)).fetchone():
                raise Conflict('Capability sequence reused across kinds')
            last = last_sequence(con,execution_id)
            if policy.version==2 and con.execute("SELECT 1 FROM external_calls WHERE execution_id=? AND status='PENDING'",(execution_id,)).fetchone():
                raise Conflict('Previous capability result is unresolved')
            if con.execute("SELECT 1 FROM managed_resource_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(execution_id,)).fetchone():
                raise Conflict('Previous capability result is unresolved')
            if con.execute("SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(execution_id,)).fetchone():
                raise Conflict('Previous capability result is unresolved')
            if seq != last + 1:
                raise Conflict('Capability sequence must be contiguous')
            if con.execute('SELECT count(*) FROM capability_calls WHERE namespace_id=?', (namespace['id'],)).fetchone()[0] >= 4096:
                raise Quota('Namespace call history quota exceeded')
            if op not in json.loads(binding['operations_json']):
                denied = denied or 'OPERATION_NOT_ALLOWED'
            response = {'seq': seq, 'ok': False, 'error': denied} if denied else {'seq': seq, 'ok': True}
            if not denied:
                old = con.execute('SELECT value_json FROM memory_documents WHERE namespace_id=? AND key=?', (namespace['id'], key)).fetchone()
                if op == 'get':
                    response.update(found=old is not None, value=json.loads(old[0]) if old else None)
                elif op == 'delete':
                    con.execute('DELETE FROM memory_documents WHERE namespace_id=? AND key=?', (namespace['id'], key))
                    response['deleted'] = old is not None
                else:
                    count, size = con.execute('SELECT count(*),coalesce(sum(length(CAST(value_json AS BLOB))),0) FROM memory_documents WHERE namespace_id=?', (namespace['id'],)).fetchone()
                    if count + (old is None) > 32 or size - (len(old[0].encode()) if old else 0) + len(value.encode()) > 32768:
                        response = {'seq': seq, 'ok': False, 'error': 'MEMORY_QUOTA'}
                    else:
                        con.execute('INSERT INTO memory_documents VALUES(?,?,?) ON CONFLICT(namespace_id,key) DO UPDATE SET value_json=excluded.value_json', (namespace['id'], key, value))
            status = 'OK' if response['ok'] else response['error']
            con.execute('INSERT INTO capability_calls VALUES(?,?,?,?,?,?,?,?)', (execution_id, seq, digest, namespace['id'], op, status, packed(response, 4096), time.time()))
            self.store.event(con, execution_id, 'CAPABILITY_CALL', packed({'seq': seq, 'capability': 'memory', 'op': op, 'status': status, 'policy_sha256': binding['policy_sha256']}))
            return response
