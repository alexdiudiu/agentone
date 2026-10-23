import base64
import hashlib
import json
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from provider.agent_domain import AgentDomain, Missing, Quota, PROTOCOL
from provider.capabilities import Capabilities
from provider.capability_mailbox import READ, WRITE
from provider.db import Conflict, Store


class CapabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name); self.store.init()
        self.store.seed_users({x: {'token': x * 40, 'role': 'user'} for x in ('a', 'b')})
        self.agents = AgentDomain(self.store); self.cap = Capabilities(self.store)
        self.namespace = self.cap.create('a', 'private')
        self.asset = self.agents.asset('a', 'test'); source = b'print(1)'
        self.version = self.agents.version('a', self.asset['id'], base64.b64encode(source).decode(), hashlib.sha256(source).hexdigest(), PROTOCOL)
        self.workspace = self.agents.workspace('a', 'test')
        self.config = {'runtime_kind': 'vm', 'required_isolation': 'dedicated_kernel', 'timeout_seconds': 30}
        self.binding = {'namespace_id': self.namespace['id'], 'operations': ['get', 'put', 'delete']}
        self.revision = self.agents.revision('a', self.version['id'], self.workspace['id'], self.config, self.binding)
        self.eid = self.agents.submit('a', self.revision['id'], 0, {}, 'test')
        self.execution, self.lease = self.store.admit()
        self.store.set_lease(self.lease['id'], 'READY', 'guest')
        self.store.transition(self.eid, 'RUNNING')

    def tearDown(self):
        self.tmp.cleanup()

    def call(self, seq, op='get', key='private-key', **kw):
        return self.cap.call(self.eid, self.lease['id'], {'seq': seq, 'op': op, 'key': key, **kw})

    def test_owner_immutable_binding_and_legacy_context(self):
        with self.assertRaises(Missing): self.cap.get('b', self.namespace['id'])
        with self.assertRaises(Missing): self.cap.delete('b', self.namespace['id'])
        with self.assertRaises(Missing): self.cap.revoke('b', self.revision['id'])
        foreign = self.cap.create('b', 'foreign')
        with self.assertRaises(Missing): self.agents.revision('a', self.version['id'], self.workspace['id'], self.config, {**self.binding, 'namespace_id': foreign['id']})
        with self.assertRaises(ValueError): self.agents.revision('a', self.version['id'], self.workspace['id'], self.config, {**self.binding, 'operations': ['put', 'put']})
        refs = json.loads(self.execution['request_json'])['_agent']['memory_binding']
        self.assertEqual(refs['operations'], ['delete', 'get', 'put'])
        _, context, _ = self.agents.prepare(self.execution)
        self.assertIn('capabilities', context); self.assertNotIn(self.namespace['id'], json.dumps(context))
        legacy = self.agents.revision('a', self.version['id'], self.workspace['id'], self.config)
        with self.store.tx() as con: self.assertIsNone(self.cap.binding(con, legacy['id']))

    def test_atomic_put_replay_conflict_and_metadata_only_audit(self):
        first = self.call(1, 'put', value={'secret': 'private-value'})
        self.assertEqual(self.call(1, 'put', value={'secret': 'private-value'}), first)
        with self.assertRaises(Conflict): self.call(1, 'put', value='different')
        with self.assertRaises(Conflict): self.call(3)
        self.assertEqual(self.call(2)['value'], {'secret': 'private-value'})
        self.assertTrue(self.call(3, 'delete')['deleted'])
        self.assertFalse(self.call(4)['found'])
        audit = json.dumps(self.cap.events('a', self.namespace['id']))
        self.assertNotIn('private-value', audit); self.assertNotIn('private-key', audit)
        self.assertEqual(len(self.cap.events('a', self.namespace['id'], after=2)), 2)
        events = json.dumps(self.store.query("SELECT detail FROM events WHERE kind='CAPABILITY_CALL'"))
        self.assertNotIn('private-value', events); self.assertNotIn('private-key', events)
        self.assertEqual(len(self.store.query('SELECT * FROM capability_calls')), 4)

    def test_transaction_failure_rolls_back_write_and_ledger(self):
        with patch.object(self.store, 'event', side_effect=RuntimeError('transaction failure')):
            with self.assertRaises(RuntimeError): self.call(1, 'put', value='not committed')
        self.assertEqual(self.store.query('SELECT * FROM memory_documents'), [])
        self.assertEqual(self.store.query('SELECT * FROM capability_calls'), [])

    def test_revoke_and_delete_reject_cached_read_and_scrub(self):
        self.call(1, 'put', value='private-value'); self.call(2)
        self.cap.revoke('a', self.revision['id'])
        self.assertEqual(self.call(2)['error'], 'BINDING_REVOKED')
        self.assertEqual(self.call(3, 'put', value='no')['error'], 'BINDING_REVOKED')
        self.assertEqual(self.cap.get('a', self.namespace['id'])['document_count'], 1)
        self.cap.delete('a', self.namespace['id'])
        self.assertEqual(self.call(2)['error'], 'NAMESPACE_DELETED')
        self.assertEqual(self.store.query('SELECT * FROM memory_documents'), [])
        self.assertTrue(all(not x['response_json'] for x in self.store.query('SELECT response_json FROM capability_calls')))
        with self.assertRaises(Missing): self.cap.get('a', self.namespace['id'])

    def test_readonly_and_binding_drift(self):
        with self.store.tx() as con:
            con.execute("UPDATE memory_bindings SET operations_json='[\"get\"]' WHERE revision_id=?", (self.revision['id'],))
        with self.assertRaises(ValueError): self.call(1, 'put', value='no')
        # A legitimately pinned read-only binding denies a write rather than broadening permission.
        with self.store.tx() as con:
            request = json.loads(self.execution['request_json']); request['_agent']['memory_binding'] = self.cap.binding(con, self.revision['id'])
            con.execute('UPDATE infra_executions SET request_json=? WHERE id=?', (json.dumps(request), self.eid))
        self.assertEqual(self.call(1, 'put', value='no')['error'], 'OPERATION_NOT_ALLOWED')

    def test_cancel_expiry_wronglease_terminal_and_prior_write_semantics(self):
        self.call(1, 'put', value='already committed')
        with self.assertRaises(Conflict): self.cap.call(self.eid, 'foreign-lease', {'seq': 2, 'op': 'get', 'key': 'key'})
        self.store.cancel(self.eid)
        with self.assertRaises(Conflict): self.call(2, 'put', value='too late')
        self.store.transition(self.eid, 'CANCELED')
        self.assertEqual(self.store.query('SELECT value_json FROM memory_documents')[0]['value_json'], '"already committed"')
        with self.assertRaises(Conflict): self.call(1, 'put', value='already committed')
        with self.store.tx() as con:
            con.execute("UPDATE infra_executions SET state='RUNNING',cancel_requested=0 WHERE id=?", (self.eid,))
            con.execute('UPDATE runtime_leases SET expires_at=? WHERE id=?', (time.time()-1, self.lease['id']))
        with self.assertRaises(Conflict): self.call(2)

    def test_request_and_resource_limits(self):
        for request in ({'seq': True, 'op': 'get', 'key': 'x'}, {'seq': 1, 'op': 'get', 'key': 'x', 'namespace_id': 'foreign'}, {'seq': 1, 'op': 'exec', 'key': 'x'}, {'seq': 1, 'op': 'get', 'key': '../x'}):
            with self.assertRaises(ValueError): self.cap.call(self.eid, self.lease['id'], request)
        with self.assertRaises(Quota): self.call(1, 'put', value='x'*1025)
        with self.store.tx() as con:
            for i in range(32): con.execute('INSERT INTO memory_documents VALUES(?,?,?)', (self.namespace['id'], str(i), '1'))
        self.assertEqual(self.call(1, 'put', value=2)['error'], 'MEMORY_QUOTA')
        for seq in range(2,17): self.call(seq)
        with self.assertRaises(ValueError): self.call(17)
        for i in range(7): self.cap.create('a', str(i))
        with self.assertRaises(Quota): self.cap.create('a', 'excess')
        self.cap.delete('a', self.namespace['id']); self.cap.create('a', 'replacement')

    def test_mailbox_fixed_snippets_bounds_links_and_atomic_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            read = READ.replace("'/workspace'", repr(tmp)); write = WRITE.replace("'/workspace'", repr(tmp))
            def run(code, *args):
                return subprocess.run(['python3', '-I', '-c', code, *args], capture_output=True)
            self.assertEqual(json.loads(run(read).stdout), None)
            request = root/'capability-request.json'; request.write_text('{"seq":1}')
            self.assertEqual(json.loads(run(read).stdout), {'seq':1})
            request.write_bytes(b'x'*4097); self.assertNotEqual(run(read).returncode, 0)
            request.unlink(); request.symlink_to('/etc/passwd'); self.assertNotEqual(run(read).returncode, 0)
            request.unlink(); request.mkdir(); self.assertNotEqual(run(read).returncode, 0)
            payload = base64.b64encode(b'{"seq":1,"ok":true}').decode()
            response = root/'capability-response.json'; response.symlink_to('/etc/passwd')
            self.assertEqual(run(write, payload).returncode, 0)
            self.assertFalse(response.is_symlink()); self.assertTrue(json.loads(response.read_text())['ok'])
            (root/'capability-response.tmp').symlink_to('/etc/passwd'); self.assertNotEqual(run(write, payload).returncode, 0)
