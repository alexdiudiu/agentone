import base64
import copy
import io
import json
import runpy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from provider.agent_domain import AgentDomain
from provider.capabilities import Capabilities
from provider.db import Conflict
from provider.drafts import Drafts
from provider.external_capabilities import ExternalCapabilities
from provider.harness_contract import catalog
from provider.infra_configuration import catalog as infrastructure_catalog
from provider.infra_control import InfraControl
from provider.model_protocol_v2 import TOOL_CATALOG
from tests import test_conversations_core as core


class HarnessBindingTests(unittest.TestCase):
    def setUp(self):
        core.ConversationsCore.setUp(self)
        self.store.seed_users({'operator': {'role': 'user', 'token': 'o'*40, 'grants': ['platform:manage']}})
        self.infra = InfraControl(self.store, lambda kinds: {k: {'ok': True, 'managed_instances': 0} for k in kinds})
        self.provider = self.infra.create_provider('operator', {'name': 'Main', 'adapter': 'local-sandbox-v1', 'config_ref': 'local-lab', 'runtime_kinds': ['vm']}, 'provider')
        self.template = self.infra.create_template('operator', self.provider['id'], infrastructure_catalog()['profiles'][2], 'template')
        self.infra_action('verify')
        self.infra.template_action('operator', self.template['id'], {'action': 'verify', 'expected_revision': 0}, 'template-verify')
        self.infra_action('enable')
        with self.store.tx() as con:
            con.execute("INSERT INTO owner_grants VALUES('alice','model:deepseek-anthropic-v1')")

    tearDown = core.ConversationsCore.tearDown
    submit = core.ConversationsCore.submit

    def infra_action(self, action):
        p = self.infra.get_provider('operator', self.provider['id'])
        return self.infra.provider_action('operator', p['id'], {'action': action, 'expected_revision': p['revision']}, action + str(p['revision']))

    def selection(self, *, workspace=('read_file',), model=False, standard=False, memory=('get', 'put'), mcp=('runtime_info',)):
        c = catalog()
        caps = []
        for name, ops in [('workspace', workspace), ('memory', memory), ('mcp', mcp), ('model', ('call',) if model else ())]:
            if ops:
                caps.append({'capability_id': name, 'implementation_id': c['capabilities'][name]['implementation_id'], 'operations': list(ops)})
        return {'template_id': self.template['id'], 'declaration': {'harness_id': 'standard-loop-v1' if standard else 'byo-python-v2',
            'protocol': 'agentone-conversation-v2', 'dependency_profile': 'stdlib-v1', 'catalog_sha256': c['catalog_sha256'], 'capabilities': caps}}

    def publish(self, selection=None, key='bound', model=False):
        selection = selection or self.selection(model=model)
        return self.domain.publish('alice', self.product['id'], self.policy | {'model': model}, '', key, harness=selection)

    def running(self, selection=None, model=False):
        pub = self.publish(selection, model=model)
        self.conv = self.domain.create('alice', pub['id'], 'bound-conversation')
        turn = self.submit()
        execution, lease = self.store.admit()
        self.assertEqual(execution['id'], turn['execution_id'])
        self.store.set_lease(lease['id'], 'READY')
        self.store.transition(execution['id'], 'RUNNING')
        return pub, execution, lease

    def test_binding_is_immutable_and_main_template_is_pinned_to_execution(self):
        selected = self.selection()
        before = copy.deepcopy(selected)
        pub = self.publish(selected)
        self.assertEqual(selected, before)
        self.assertEqual(self.publish(selected), pub)
        self.assertEqual(len(self.store.query('SELECT * FROM publication_harness')), 1)
        self.conv = self.domain.create('alice', pub['id'], 'bound-conversation')
        turn = self.submit()
        request = json.loads(self.store.query('SELECT request_json FROM infra_executions WHERE id=?', (turn['execution_id'],))[0]['request_json'])
        self.assertEqual(request['_agent']['harness_sha256'], pub['harness']['binding_sha256'])
        self.assertEqual(request['_plan']['registry_template_id'], self.template['id'])
        with self.assertRaises(Exception):
            self.domain.create('bob', pub['id'], 'foreign')

    def test_mismatched_policy_and_loop_roll_back_publication(self):
        before = len(self.store.query('SELECT * FROM conversation_publications'))
        for selected in [self.selection(memory=('get',)), self.selection(standard=True, model=True), self.selection(mcp=())]:
            with self.assertRaises(ValueError):
                self.publish(selected, 'bad')
        self.assertEqual(len(self.store.query('SELECT * FROM conversation_publications')), before)
        self.assertEqual(self.store.query('SELECT * FROM publication_harness'), [])

    def test_unselected_workspace_is_not_imported_or_persisted(self):
        pub = self.publish(self.selection(workspace=()))
        self.conv = self.domain.create('alice', pub['id'], 'bound-conversation')
        AgentDomain(self.store).update_workspace('alice', self.conv['workspace_id'], 0, {'secret.txt': base64.b64encode(b'private fixture').decode()})
        turn = self.submit()
        execution, lease = self.store.admit()
        self.store.set_lease(lease['id'], 'READY')
        self.store.transition(execution['id'], 'RUNNING')
        source, context, files = self.domain.prepare(execution)
        self.assertEqual(files, {})
        self.assertEqual(context['attachments'], [])
        self.assertEqual(context['harness']['workspace_operations'], [])
        self.store.transition(execution['id'], 'COLLECTING')
        output = {'protocol': 'agentone-conversation-v2', 'assistant_message': 'ok', 'result': {}, 'workspace_commit': {'files': ['out.txt']}}
        with self.assertRaises(ValueError):
            self.domain.complete(execution, output, {'out.txt': base64.b64encode(b'not allowed').decode()}, '')
        self.assertEqual(self.store.query('SELECT * FROM conversation_results'), [])

    def test_model_gateway_cannot_add_unselected_file_tools(self):
        pub, execution, lease = self.running(self.selection(workspace=(), model=True), model=True)
        calls = []
        external = ExternalCapabilities(self.store, lambda request, check: calls.append(request))
        request = {'seq': 1, 'op': 'model.call', 'messages': [{'role': 'user', 'content': 'hello'}], 'tools': [TOOL_CATALOG['read_file']]}
        with self.assertRaises(ValueError):
            external.call(execution['id'], lease['id'], request)
        self.assertEqual(calls, [])
        self.assertEqual(self.store.query('SELECT * FROM external_calls'), [])

    def test_model_audit_records_only_public_tool_names_and_binding(self):
        pub,execution,lease=self.running(model=True)
        def backend(request,check):
            return {'content':[{'type':'text','text':'answer'}],'stop_reason':'end_turn','model':'fixture','usage':{},'real_model_call':True}
        request={'seq':1,'op':'model.call','messages':[{'role':'user','content':'private fixture prompt'}],'tools':[TOOL_CATALOG['read_file']]}
        result=ExternalCapabilities(self.store,backend).call(execution['id'],lease['id'],request)
        self.assertTrue(result['ok'])
        event=self.store.query("SELECT detail FROM events WHERE execution_id=? AND kind='CAPABILITY_CALL'",(execution['id'],))[0]['detail']
        self.assertNotIn('private fixture prompt',event)
        self.assertEqual(json.loads(event)['declared_tools'],['read_file'])
        self.assertEqual(json.loads(event)['harness_sha256'],pub['harness']['binding_sha256'])

    def test_memory_revocation_blocks_memory_and_model_cached_results(self):
        pub, execution, lease = self.running(model=True)
        memory = Capabilities(self.store)
        eid, lid = execution['id'], lease['id']
        put = {'seq': 1, 'op': 'put', 'key': 'private', 'value': {'fixture': 'sensitive'}}
        get = {'seq': 2, 'op': 'get', 'key': 'private'}
        self.assertTrue(memory.call(eid, lid, put)['ok'])
        self.assertTrue(memory.call(eid, lid, get)['ok'])
        calls = []
        def backend(request, check):
            calls.append(1)
            return {'content': [{'type': 'text', 'text': 'fixture answer'}], 'stop_reason': 'end_turn', 'model': 'fixture', 'usage': {}, 'real_model_call': True}
        external = ExternalCapabilities(self.store, backend)
        request = {'seq': 3, 'op': 'model.call', 'messages': [{'role': 'user', 'content': 'hello'}], 'tools': []}
        self.assertTrue(external.call(eid, lid, request)['ok'])
        with self.store.tx() as con:
            con.execute("UPDATE memory_bindings SET state='REVOKED' WHERE revision_id=?", (self.conv['revision_id'],))
        for response in [memory.call(eid, lid, get), external.call(eid, lid, request)]:
            self.assertFalse(response['ok'])
            self.assertNotIn('sensitive', json.dumps(response))
            self.assertNotIn('fixture answer', json.dumps(response))
        self.assertEqual(len(calls), 1)

    def test_template_rebinding_rejects_fixed_queued_execution(self):
        pub = self.publish()
        self.conv = self.domain.create('alice', pub['id'], 'bound-conversation')
        turn = self.submit()
        template = self.infra.create_template('operator', self.provider['id'], infrastructure_catalog()['profiles'][2] | {'version': '2'}, 'new-template')
        self.infra.template_action('operator', template['id'], {'action': 'verify', 'expected_revision': 0}, 'new-template-verify')
        self.infra_action('enable')
        self.assertIsNone(self.store.admit())
        self.assertEqual(self.store.query('SELECT state FROM infra_executions WHERE id=?', (turn['execution_id'],))[0]['state'], 'FAILED')
        with self.assertRaises(Conflict):
            self.domain.create('alice', pub['id'], 'old-template')

    def test_provider_drain_does_not_interrupt_existing_capability_calls(self):
        pub, execution, lease = self.running()
        self.infra_action('drain')
        result = Capabilities(self.store).call(execution['id'], lease['id'], {'seq': 1, 'op': 'get', 'key': 'key'})
        self.assertTrue(result['ok'])
        with self.assertRaises(Conflict):
            self.domain.create('alice', pub['id'], 'draining')

    def test_frozen_catalog_and_runtime_drift_have_distinct_behavior(self):
        pub = self.publish()
        with patch('provider.harness_contract.catalog', side_effect=RuntimeError('new directory unavailable')):
            with self.store.tx() as con:
                self.assertEqual(self.domain.publication(con, 'alice', pub['id'])['id'], pub['id'])
        with patch('provider.runtime_assets.current', return_value={}),patch('provider.runtime_assets.ROOT',Path('/unavailable-fixture-runtime-bundles')):
            with self.assertRaises(Conflict):
                self.domain.create('alice', pub['id'], 'drift')

    def test_previous_release_runs_exact_guest_bytes_without_repinning(self):
        from provider import runtime_assets
        from provider.worker import Worker
        from tests.test_conversation_execution import Adapter
        old_folder=next(runtime_assets.ROOT.iterdir())
        old={n:(old_folder/n).read_bytes() for n in runtime_assets.FILES}
        with patch('provider.harness_bindings.runtime_fingerprints',return_value=runtime_assets.fingerprint(old)):
            pub=self.publish()
        before=self.store.query('SELECT * FROM publication_harness')
        self.conv=self.domain.create('alice',pub['id'],'compat-conversation')
        self.submit();adapter=Adapter();Worker(self.store,{'vm':adapter}).tick()
        files=adapter.instances[0].files
        for name in runtime_assets.FILES:
            target={'conversation_runner.py':'analyze.py','capability_client_v2.py':'capability_client.py'}.get(name,name)
            self.assertEqual(files[target],old[name])
        self.assertEqual(self.domain.get('alice',self.conv['id'])['turns'][0]['state'],'SUCCEEDED')
        self.assertEqual(before,self.store.query('SELECT * FROM publication_harness'))

    def test_schema12_upgrade_preserves_all_existing_rows_and_adds_no_bindings(self):
        with self.store.tx() as con:
            con.execute('DROP TABLE publication_harness')
            con.execute('DELETE FROM schema_version WHERE version=13')
            names=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            before={name:[tuple(r) for r in con.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in names}
        self.store.init();self.store.init()
        with self.store.tx() as con:
            after={name:[tuple(r) for r in con.execute('SELECT * FROM '+name+' ORDER BY rowid')] for name in names}
        self.assertEqual(before,after)
        self.assertEqual(self.store.query('SELECT * FROM publication_harness'),[])

    def test_tampered_binding_is_not_accepted_as_a_declaration(self):
        pub=self.publish()
        with self.store.tx() as con:
            row=con.execute('SELECT binding_json FROM publication_harness WHERE publication_id=?',(pub['id'],)).fetchone()
            binding=json.loads(row[0]);binding['model_tools']=[TOOL_CATALOG['write_file']]
            con.execute('UPDATE publication_harness SET binding_json=? WHERE publication_id=?',(json.dumps(binding),pub['id']))
        with self.assertRaises(Conflict):
            self.domain.create('alice',pub['id'],'tampered')

    def test_draft_cannot_silently_drop_explicit_harness(self):
        body = {'name': 'Harness draft', 'mode': 'byo', 'source_b64': self.registration['source_b64'], 'dependency_profile': 'stdlib-v1',
                'input_mode': 'text', 'prompt_mode': 'external', 'system': '', 'policy': self.policy, 'harness': self.selection()}
        drafts = Drafts(self.store)
        draft = drafts.create('alice', body, 'draft')
        old = drafts.release('alice', draft['id'], 0, 'publish', 'old')['publication']
        with self.assertRaises(ValueError):
            drafts.update('alice', draft['id'], 0, {k: v for k, v in body.items() if k != 'harness'}, 'drop')
        changed = body | {'system': 'new instructions'}
        drafts.update('alice', draft['id'], 0, changed, 'update')
        new = drafts.release('alice', draft['id'], 1, 'publish', 'new')['publication']
        self.assertEqual(old['snapshot']['system'], '')
        self.assertEqual(new['snapshot']['system'], 'new instructions')
        self.assertEqual(new['harness']['manifest'], old['harness']['manifest'])

    def test_standard_loop_actually_sends_only_selected_tools(self):
        selected = self.selection(standard=True, model=True, memory=(), mcp=())
        body = {'name': 'Standard Harness', 'mode': 'configured', 'source_b64': '', 'dependency_profile': 'stdlib-v1',
                'input_mode': 'text', 'prompt_mode': 'external', 'system': '',
                'policy': self.policy | {'model': True, 'memory_operations': [], 'mcp_tools': []}, 'harness': selected}
        drafts = Drafts(self.store)
        draft = drafts.create('alice', body, 'standard')
        released = drafts.release('alice', draft['id'], 0, 'debug', 'standard-release')
        self.conv = released['conversation']
        self.submit()
        execution, lease = self.store.admit()
        self.store.set_lease(lease['id'], 'READY')
        self.store.transition(execution['id'], 'RUNNING')
        source, context, files = self.domain.prepare(execution)
        observed = []
        def call(op, **kwargs):
            observed.extend(tool['name'] for tool in kwargs['tools'])
            return {'ok': True, 'content': [{'type': 'text', 'text': 'fixture response'}], 'stop_reason': 'end_turn'}
        from provider import model_protocol_v2
        def trusted_fixture(path):
            if path == '/workspace/capability_client.py':
                return {'call': call}
            if path == '/workspace/model_protocol_v2.py':
                return vars(model_protocol_v2)
            raise AssertionError('Unexpected platform fixture path')
        # Execute only the platform-owned standard Loop source, with a fake model
        # transport. No user code, filesystem tool or real model is executed.
        with patch('runpy.run_path', side_effect=trusted_fixture), patch.object(sys, 'stdin', io.StringIO(json.dumps(context))), patch.object(sys, 'stdout', io.StringIO()):
            exec(compile(source, '<trusted-standard-loop>', 'exec'), {})
        self.assertEqual(observed, ['read_file'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
