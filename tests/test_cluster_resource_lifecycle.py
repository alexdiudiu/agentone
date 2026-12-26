"""Local API/transaction guards; PostgreSQL behavior uses a dedicated *_test DB."""
import contextlib
import os
import unittest
from unittest.mock import Mock, patch

import pytest

from agentone.api import Handler
from agentone.lifecycle import LifecycleError, LifecycleStore


@pytest.mark.parametrize('kind', ['agents', 'deployments', 'applications', 'skills', 'knowledge', 'publications'])
def test_owner_is_taken_from_authenticated_user(kind):
    handler = object.__new__(Handler)
    handler.path = f'/api/{kind}/00000000-0000-0000-0000-000000000001/lifecycle'
    handler._user = lambda: {'id': 'owner-a', 'username': 'alice'}
    handler._body = lambda: {'action': 'offline', 'owner_id': 'owner-b'}
    handler._send = Mock()
    handler.ledger = Mock()
    with patch('agentone.api.LifecycleStore') as store:
        store.return_value.transition.return_value = {'state': 'OFFLINE'}
        handler.do_POST()
        assert store.return_value.transition.call_args.args == (
            'owner-a', kind, handler.path.split('/')[3], 'offline', 'alice')
    handler._send.assert_called_once_with(200, {'state': 'OFFLINE'})


def test_anonymous_cannot_change_lifecycle():
    handler = object.__new__(Handler)
    handler.path = '/api/agents/00000000-0000-0000-0000-000000000001/lifecycle'
    handler._user = lambda: None
    handler._send = Mock()
    with patch('agentone.api.LifecycleStore') as store:
        handler.do_POST()
        store.assert_not_called()
    assert handler._send.call_args.args[0] == 401


def test_workload_cannot_delete_owner_resource():
    handler = object.__new__(Handler)
    handler.path = '/api/skills/00000000-0000-0000-0000-000000000001'
    handler._principal = lambda: {'kind': 'workload'}
    handler._send = Mock()
    with patch('agentone.api.LifecycleStore') as store:
        handler.do_DELETE()
        store.assert_not_called()
    assert handler._send.call_args.args[0] == 403


@pytest.mark.parametrize('kind', ['agents', 'deployments', 'applications', 'skills', 'knowledge'])
def test_existing_delete_route_uses_same_guard(kind):
    handler = object.__new__(Handler)
    handler.path = f'/api/{kind}/00000000-0000-0000-0000-000000000001'
    handler._principal = lambda: {'kind': 'user', 'user': {'id': 'owner-a', 'username': 'alice'}}
    handler._send = Mock()
    handler.ledger = Mock()
    with patch('agentone.api.LifecycleStore') as store:
        store.return_value.transition.side_effect = LifecycleError('请先下线')
        handler.do_DELETE()
        assert store.return_value.transition.call_args.args[3] == 'delete'
    handler._send.assert_called_once_with(409, {'error': '请先下线'})


class TransactionProbe:
    """Scripted DB boundary for failure/atomicity checks, not SQL validation."""
    def __init__(self, state='ACTIVE', blocker=None):
        self.calls = []
        self.state = state
        self.blocker = blocker
        self.committed = False

    @contextlib.contextmanager
    def _tx(self):
        yield self
        self.committed = True

    def get(self, job_id):
        return None

    def run(self, sql, **params):
        self.calls.append((sql, params))
        if 'SELECT state,fence_token FROM ledger_jobs' in sql:
            return [('RUNNING', 1)]
        if 'FOR UPDATE' in sql:
            return [] if self.state is None else [(self.state,)]
        if sql.startswith('SELECT 1') and self.blocker and self.blocker in sql:
            return [(1,)]
        return []


@pytest.mark.parametrize('state', [None, 'ACTIVE', 'DELETED'])
def test_missing_active_or_deleted_cannot_be_deleted(state):
    db = TransactionProbe(state)
    with pytest.raises(LifecycleError):
        LifecycleStore(db).transition('alice', 'applications', 'app', 'delete', 'alice')
    assert not db.committed
    assert not any(sql.startswith(('UPDATE', 'INSERT', 'DELETE')) for sql, _ in db.calls)


@pytest.mark.parametrize('blocker', ['agent_sessions', 'ledger_jobs', 'application_deployments'])
def test_deletion_blocker_never_mutates_resources_or_ledger(blocker):
    db = TransactionProbe('OFFLINE', blocker)
    with pytest.raises(LifecycleError):
        LifecycleStore(db).transition('alice', 'deployments', 'service', 'delete', 'alice')
    assert not db.committed
    assert not any(sql.startswith(('UPDATE', 'INSERT', 'DELETE')) for sql, _ in db.calls)


def test_application_stop_and_audit_share_transaction_and_revoke_tokens():
    db = TransactionProbe()
    LifecycleStore(db).transition('alice', 'applications', 'app', 'offline', 'alice')
    assert db.committed
    assert any("UPDATE application_credentials SET state='REVOKED'" in sql for sql, _ in db.calls)
    assert any('INSERT INTO audit_events' in sql for sql, _ in db.calls)
    assert not any('ledger_jobs' in sql for sql, _ in db.calls)


DSN = os.environ.get('LEDGER_DSN')


@unittest.skipUnless(DSN, 'LEDGER_DSN not set; PostgreSQL lifecycle tests not run')
class LifecyclePostgresTests(unittest.TestCase):
    def setUp(self):
        import uuid
        from provider.task_ledger import Ledger, ensure_test_database
        from agentone.store import PlatformStore
        from agentone.product import ProductStore
        from agentone.capabilities import CapabilityStore
        self.db = Ledger(DSN)
        ensure_test_database(self.db.current_database())
        self.db.init_schema()
        self.platform = PlatformStore(self.db)
        self.platform.init()
        self.product = ProductStore(self.db)
        self.product.init()
        self.caps = CapabilityStore(self.db)
        self.caps.init()
        suffix = uuid.uuid4().hex
        self.owner = self.platform.create_user('lifecycle-' + suffix, suffix)
        self.other = self.platform.create_user('lifecycle-other-' + suffix, suffix + 'other')
        self.life = LifecycleStore(self.db)
        self.agent = self.platform.create_agent(self.owner, 'Lifecycle', 'container', {})
        self.product.save_draft(self.owner, self.agent, 'configured', 'container', 'test instructions')
        self.version = self.product.create_version(self.owner, self.agent, 'configured', 'container', 'test instructions')
        self.pub = self.product.publish(self.owner, self.agent, self.version['id'])['id']
        self.service = self.product.deploy(self.owner, self.agent, self.pub, 'test service')['id']

    def tearDown(self):
        with self.db._tx() as con:
            for owner in (self.owner, self.other):
                con.run('DELETE FROM application_deployments WHERE application_id IN (SELECT id FROM customer_applications WHERE owner_id=:o)', o=owner)
                con.run('DELETE FROM application_credentials WHERE application_id IN (SELECT id FROM customer_applications WHERE owner_id=:o)', o=owner)
                con.run('DELETE FROM agent_executions WHERE turn_id IN (SELECT id FROM agent_turns WHERE owner_id=:o)', o=owner)
                con.run('DELETE FROM agent_turns WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM agent_sessions WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM ledger_events WHERE job_id IN (SELECT id FROM ledger_jobs WHERE tenant=:o)', o=owner)
                con.run('DELETE FROM ledger_jobs WHERE tenant=:o', o=owner)
                con.run('DELETE FROM agent_service_revisions WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM memory_instances WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM agent_identities')
                con.run('DELETE FROM agent_deployments WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM agent_publications WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM agent_versions WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM agent_drafts WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM platform_agents WHERE user_id=:o', o=owner)
                con.run('DELETE FROM customer_applications WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM skill_versions WHERE skill_id IN (SELECT id FROM skills WHERE owner_id=:o)', o=owner)
                con.run('DELETE FROM skills WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM knowledge_versions WHERE document_id IN (SELECT id FROM knowledge_documents WHERE owner_id=:o)', o=owner)
                con.run('DELETE FROM knowledge_documents WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM knowledge_bases WHERE owner_id=:o', o=owner)
                con.run('DELETE FROM audit_events WHERE owner_id=:o', o=owner)
                con.run("DELETE FROM tenant_members WHERE user_id=:o", o=owner)
                con.run('DELETE FROM platform_users WHERE id=:o', o=owner)

    def change(self, kind, resource, action):
        return self.life.transition(self.owner, kind, resource, action, self.owner)

    def test_service_stops_old_session_turns_and_restores(self):
        sid = self.product.create_session(self.owner, self.service)['id']
        self.change('deployments', self.service, 'offline')
        self.assertEqual(self.product.get_session(self.owner, sid)['state'], 'CLOSED')
        with self.assertRaises(LifecycleError):
            self.product.create_session(self.owner, self.service)
        with self.assertRaises(LifecycleError):
            self.product.create_turn(self.owner, sid, 'blocked')
        self.change('deployments', self.service, 'restore')
        with self.assertRaises(LifecycleError):
            self.product.create_turn(self.owner, sid, 'closed session')
        new_sid = self.product.create_session(self.owner, self.service)['id']
        self.product.create_turn(self.owner, new_sid, 'allowed')
        self.assertEqual(self.product.get_session(self.owner, new_sid)['version_id'], self.version['id'])

    def test_offline_releases_memory_and_clears_idle_sessions(self):
        mem = self.product.create_memory_instance(
            self.owner, 'lifecycle-memory', 'explicit')['id']
        dep = self.product.deploy(self.owner, self.agent, self.pub,
                                  'memory service', memory_instance_id=mem)['id']
        sid = self.product.create_session(self.owner, dep)['id']
        self.change('deployments', dep, 'offline')
        self.assertEqual(self.product.get_session(self.owner, sid)['state'], 'CLOSED')
        instances = {m['id']: m for m in self.product.list_memory_instances(self.owner)}
        self.assertIsNone(instances[mem]['deployment_id'])
        dep2 = self.product.deploy(self.owner, self.agent, self.pub,
                                   'memory service 2', memory_instance_id=mem)['id']
        instances = {m['id']: m for m in self.product.list_memory_instances(self.owner)}
        self.assertEqual(instances[mem]['deployment_id'], dep2)
        self.change('deployments', dep, 'delete')

    def test_active_runtime_instances_lists_running_job(self):
        sid = self.product.create_session(self.owner, self.service)['id']
        job = self.db.enqueue('agent_turn', {'deployment_id': self.service,
                                             'session_id': sid,
                                             'agent_id': self.agent},
                              tenant=self.owner)
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET state='RUNNING',runtime_ref='agentone-task-v739',runtime_state='running' WHERE id=:i", i=job)
        items = self.product.active_runtime_instances(self.owner, self.service)
        row = next((item for item in items if item['id'] == job), None)
        self.assertIsNotNone(row)
        self.assertEqual(row['runtime_ref'], 'agentone-task-v739')
        self.assertEqual(row['session_id'], sid)
        self.assertEqual(row['state'], 'RUNNING')

    def test_agent_reference_and_owner_guards(self):
        with self.assertRaises(LifecycleError):
            self.change('agents', self.agent, 'offline')
        with self.assertRaises(LifecycleError):
            self.life.transition(self.other, 'deployments', self.service, 'offline', self.other)
        self.change('deployments', self.service, 'offline')
        self.change('deployments', self.service, 'delete')
        self.change('agents', self.agent, 'offline')
        with self.assertRaises(LifecycleError):
            self.product.deploy(self.owner, self.agent, self.pub, 'blocked')
        self.change('agents', self.agent, 'delete')
        self.assertIsNone(self.platform.get_agent(self.owner, self.agent))
        self.assertIsNotNone(self.product.get_version(self.owner, self.version['id']))

    def test_application_revocation_is_not_reversed(self):
        app = self.product.create_application(self.owner, 'app')['id']
        self.product.bind_application_deployment(self.owner, app, self.service)
        token = self.product.issue_application_credential(self.owner, app)['token']
        self.assertIsNotNone(self.product.application_by_token(token, self.service))
        self.change('applications', app, 'offline')
        self.assertIsNone(self.product.application_by_token(token, self.service))
        with self.assertRaises(LifecycleError):
            self.product.issue_application_credential(self.owner, app)
        with self.assertRaises(LifecycleError):
            self.change('applications', app, 'delete')
        self.change('applications', app, 'restore')
        self.assertIsNone(self.product.application_by_token(token, self.service))
        self.assertIsNotNone(self.product.application_by_token(self.product.issue_application_credential(self.owner, app)['token'], self.service))
        self.change('applications', app, 'offline')
        self.product.unbind_application_deployment(self.owner, app, self.service)
        self.change('applications', app, 'delete')
        self.assertEqual(self.product.list_applications(self.owner), [])

    def test_capability_offline_preserves_pinned_runtime_but_blocks_binding(self):
        from agentone.capabilities import CapabilityError
        skill = self.caps.create_skill(self.owner, 'skill', 'instructions')
        kn = self.caps.create_document(self.owner, 'knowledge', 'known fact')
        caps = {'skill_version_ids': [skill['version_id']], 'knowledge_version_ids': [kn['version_id']]}
        self.product.save_draft(self.owner, self.agent, 'configured', 'container', 'test', capabilities=caps)
        for kind, item in [('skills', skill), ('knowledge', kn)]:
            self.change(kind, item['id'], 'offline')
            with self.assertRaises(CapabilityError):
                self.caps.normalize(self.owner, caps)
            with self.assertRaises(LifecycleError):
                self.change(kind, item['id'], 'delete')
        self.assertTrue(self.caps.runtime_context(self.owner, caps)['skills'])
        self.assertTrue(self.caps.search_knowledge(self.owner, [kn['version_id']], 'known'))
        self.product.save_draft(self.owner, self.agent, 'configured', 'container', 'test', capabilities={})
        for kind, item in [('skills', skill), ('knowledge', kn)]:
            self.change(kind, item['id'], 'delete')
            with self.assertRaises(LifecycleError):
                self.change(kind, item['id'], 'restore')

    def test_unreleased_ledger_blocks_deletion_after_product_terminal(self):
        sid = self.product.create_session(self.owner, self.service)['id']
        turn = self.product.create_turn(self.owner, sid, 'test')
        job = self.db.enqueue('agent_turn', {'agent_id': self.agent}, tenant=self.owner)
        self.product.attach_turn_job(turn['id'], job)
        self.product.finish_turn(turn['id'], 'CANCELLED')
        self.product.close_session(self.owner, sid)
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET state='CANCELLED',release_state='PENDING',runtime_ref='test-pod' WHERE id=:i", i=job)
        self.change('deployments', self.service, 'offline')
        with self.assertRaises(LifecycleError):
            self.change('deployments', self.service, 'delete')
        with self.db._tx() as con:
            con.run("UPDATE ledger_jobs SET release_state='RELEASED' WHERE id=:i", i=job)
        self.change('deployments', self.service, 'delete')

    def test_publication_requires_unreferenced_service_and_explicit_restore(self):
        with self.assertRaises(LifecycleError):
            self.change('publications', self.pub, 'offline')
        self.change('deployments', self.service, 'offline')
        self.change('deployments', self.service, 'delete')
        self.change('publications', self.pub, 'offline')
        with self.assertRaises(LifecycleError):
            self.product.publish(self.owner, self.agent, self.version['id'])
        self.change('publications', self.pub, 'restore')
        self.assertTrue(self.product.publish(self.owner, self.agent, self.version['id'])['idempotent'])

    def test_busy_session_cannot_be_closed(self):
        sid = self.product.create_session(self.owner, self.service)['id']
        turn = self.product.create_turn(self.owner, sid, 'test')
        with self.assertRaises(LifecycleError):
            self.product.close_session(self.owner, sid)
        self.product.finish_turn(turn['id'], 'SUCCEEDED')
        self.assertTrue(self.product.close_session(self.owner, sid))

    def test_owner_lock_serializes_admission_with_offline(self):
        import concurrent.futures
        from agentone.lifecycle import lock_owner
        sid = self.product.create_session(self.owner, self.service)['id']
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            with self.db._tx() as con:
                lock_owner(con, self.owner)
                future = pool.submit(self.product.create_turn, self.owner, sid, 'racing turn')
                con.run("UPDATE agent_deployments SET state='OFFLINE' WHERE id=:i", i=self.service)
            with self.assertRaises(LifecycleError):
                future.result(timeout=10)
        self.assertEqual(self.product.list_turns(self.owner, sid), [])

    def test_deleted_skill_name_can_be_reused(self):
        skill = self.caps.create_skill(self.owner, 'reuse-name', 'old instructions')
        self.change('skills', skill['id'], 'offline')
        self.change('skills', skill['id'], 'delete')
        replacement = self.caps.create_skill(self.owner, 'reuse-name', 'new instructions')
        self.assertNotEqual(skill['id'], replacement['id'])
        self.assertEqual(self.caps.skill_version(self.owner, skill['version_id'])['state'], 'DELETED')

    def test_deleting_agent_offlines_publications(self):
        self.change('deployments', self.service, 'offline')
        self.change('deployments', self.service, 'delete')
        self.change('agents', self.agent, 'offline')
        self.change('agents', self.agent, 'delete')
        self.assertFalse(any(p['state'] == 'ONLINE' for p in self.product.list_publications(self.owner, self.agent)))

    def test_queued_turn_can_start_after_service_offline(self):
        sid = self.product.create_session(self.owner, self.service)['id']
        turn = self.product.create_turn(self.owner, sid, 'accepted before offline')
        job = self.db.enqueue('agent_turn', {'agent_id': self.agent}, tenant=self.owner)
        self.product.attach_turn_job(turn['id'], job)
        self.change('deployments', self.service, 'offline')
        self.product.start_turn(turn['id'], job)
        self.assertEqual(self.product.get_turn(turn['id'])['state'], 'RUNNING')

    def test_unreleased_child_tools_and_legacy_tools_block_deletion(self):
        app = self.product.create_application(self.owner, 'tool app')['id']
        for payload in [
            {'agent_id':self.agent, 'application_id':app, 'deployment_id':self.service},
            {'agent_id':self.agent, 'application_id':app},
        ]:
            job = self.db.enqueue('code_tool', payload, tenant=self.owner)
            self.change('applications', app, 'offline')
            self.change('deployments', self.service, 'offline')
            for kind, resource in [('applications', app), ('deployments', self.service)]:
                with self.assertRaises(LifecycleError):
                    self.change(kind, resource, 'delete')
            with self.db._tx() as con:
                con.run("UPDATE ledger_jobs SET state='CANCELLED',release_state='RELEASED' WHERE id=:i", i=job)
        self.change('applications', app, 'delete')
        self.change('deployments', self.service, 'delete')


def test_tool_enqueue_attaches_authoritative_scope():
    handler = object.__new__(Handler)
    probe = TransactionProbe()
    handler.ledger = probe
    probe.enqueue = Mock(return_value='child-job')
    session = {'id':'session', 'deployment_id':'service', 'agent_id':'agent',
               'application_id':'app', 'end_user_id':'user', 'state':'ACTIVE'}
    handler._job_context = Mock(return_value=('parent-job', {}, session, {}))
    handler._enqueue_scoped_tool({'tenant':'owner', 'payload':{'fence':1}}, 'code_tool', {'agent_id':'spoofed'})
    payload = probe.enqueue.call_args.args[1]
    assert payload['agent_id'] == 'agent'
    assert payload['session_id'] == 'session'
    assert payload['deployment_id'] == 'service'
    assert payload['application_id'] == 'app'
    assert payload['parent_job_id'] == 'parent-job'


def test_tool_cannot_enqueue_after_session_closed():
    handler = object.__new__(Handler)
    handler.ledger = TransactionProbe()
    handler.ledger.enqueue = Mock()
    handler._job_context = Mock(return_value=({}, {}, {'state':'CLOSED'}, {}))
    with pytest.raises(LifecycleError):
        handler._enqueue_scoped_tool({'tenant':'owner', 'payload':{'fence':1}}, 'browser_tool', {})
    handler.ledger.enqueue.assert_not_called()


def test_legacy_links_to_lifecycle_instead_of_direct_delete():
    from agentone.api import CONSOLE
    assert 'delAgent(' not in CONSOLE
    assert '管理生命周期' in CONSOLE


def test_agents_api_preserves_lifecycle_state():
    h = object.__new__(Handler)
    h.path = '/api/agents'
    h._principal = lambda: {'kind':'user', 'user':{'id':'owner'}}
    h.store = Mock()
    h.store.list_agents.return_value = [{'id':'agent', 'name':'test', 'runtime_kind':'container', 'spec':{}, 'state':'OFFLINE'}]
    h._send = Mock()
    h.do_GET()
    assert h._send.call_args.args[1]['items'][0]['state'] == 'OFFLINE'
