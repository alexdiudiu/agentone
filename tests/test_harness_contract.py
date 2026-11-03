import copy
import importlib
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from provider.db import Store
from provider.harness_contract import CatalogChanged, catalog, compile_manifest, from_legacy_policy


def selection(name, operations):
    return {'capability_id': name, 'implementation_id': catalog()['capabilities'][name]['implementation_id'], 'operations': operations}


def declaration(standard=False):
    return {'harness_id': 'standard-loop-v1' if standard else 'byo-python-v2', 'protocol': 'agentone-conversation-v2',
            'dependency_profile': 'stdlib-v1', 'catalog_sha256': catalog()['catalog_sha256'],
            'capabilities': [selection('model', ['call'])] if standard else []}


class HarnessContractTests(unittest.TestCase):
    def test_standard_and_byo_preserve_loop_ownership_and_do_not_create_a_binding(self):
        standard = compile_manifest(declaration(True))
        byo = compile_manifest(declaration() | {'dependency_profile': 'langgraph-v1'})
        self.assertEqual((standard['loop_owner'], byo['loop_owner']), ('platform', 'agent'))
        self.assertEqual(standard['binding_state'], 'UNRESOLVED')
        self.assertEqual(byo['binding_state'], 'UNRESOLVED')
        self.assertNotIn('standard_tool_calls', byo['limits'])
        with self.assertRaises(ValueError):
            compile_manifest(declaration(True) | {'capabilities': []})
        with self.assertRaises(ValueError):
            compile_manifest(declaration(True) | {'dependency_profile': 'langgraph-v1'})

    def test_catalog_is_independent_and_schema_changes_change_its_hash(self):
        old = catalog()
        old['harnesses'].clear()
        self.assertTrue(catalog()['harnesses'])
        with patch.dict('provider.harness_contract.TOOL_CATALOG', {'new_tool': {'name': 'new_tool'}}):
            self.assertNotEqual(old['catalog_sha256'], catalog()['catalog_sha256'])
            with self.assertRaises(CatalogChanged):
                compile_manifest(declaration() | {'catalog_sha256': old['catalog_sha256']})

    def test_normalization_keeps_tools_and_native_operations_separate(self):
        value = declaration() | {'capabilities': [selection('memory', ['delete', 'get']), selection('mcp', ['workspace_rules'])]}
        first = compile_manifest(value)
        second = compile_manifest(value | {'capabilities': [selection('mcp', ['workspace_rules']), selection('memory', ['get', 'delete'])]})
        self.assertEqual(first, second)
        self.assertEqual([t['name'] for t in first['model_tools']], ['memory_get'])
        self.assertIn('delete', first['manifest']['capabilities'][1]['operations'])
        self.assertEqual(value['capabilities'][0]['operations'], ['delete', 'get'])

    def test_rejects_planned_capabilities_unknown_versions_duplicates_and_identity(self):
        for name in ['browser', 'code_execution', 'memory_longterm', 'mcp_remote']:
            with self.assertRaises(ValueError):
                compile_manifest(declaration() | {'capabilities': [selection(name, ['call'])]})
        memory = selection('memory', ['get'])
        for selections in [[memory, memory], [memory | {'operations': ['get', 'get']}],
                           [memory | {'implementation_id': 'unreviewed'}], [memory | {'owner': 'foreign'}],
                           [memory | {'operations': ['grant_all']}]]:
            with self.assertRaises(ValueError):
                compile_manifest(declaration() | {'capabilities': selections})
        for extra in [{'owner': 'foreign'}, {'url': 'https://untrusted'}, {'protocol': 'agentone-python-v1'}]:
            with self.assertRaises(ValueError):
                compile_manifest(declaration() | extra)

    def test_standard_cannot_claim_native_operations_it_does_not_implement(self):
        for item in [selection('memory', ['delete']), selection('mcp', ['workspace_rules'])]:
            with self.assertRaises(ValueError):
                compile_manifest(declaration(True) | {'capabilities': declaration(True)['capabilities'] + [item]})

    def test_legacy_policy_adapter_is_read_only_and_never_silently_drops_operations(self):
        policy = {'runtime_kind': 'vm', 'timeout_seconds': 180, 'memory_operations': ['get', 'put', 'delete'],
                  'mcp_tools': ['workspace_rules'], 'model': False}
        before = copy.deepcopy(policy)
        result = from_legacy_policy(policy, 'byo', 'langgraph-v1')
        self.assertEqual(policy, before)
        self.assertEqual(len(result['manifest']['capabilities']), 3)
        with self.assertRaises(ValueError):
            from_legacy_policy(policy | {'model': True}, 'standard', 'stdlib-v1')


class HarnessHTTPTests(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from provider.harness_api import make_router
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.init()
        self.users = {'author': {'role': 'user', 'token': 'a'*40, 'grants': ['register', 'model:deepseek-anthropic-v1']},
                      'viewer': {'role': 'user', 'token': 'v'*40, 'grants': []},
                      'no-model': {'role': 'user', 'token': 'n'*40, 'grants': ['register']}}
        self.store.seed_users(self.users)
        self.was_loaded = 'provider.api' in sys.modules
        with patch.dict(os.environ, {'PROVIDER_DATA': self.tmp.name}):
            self.api = importlib.import_module('provider.api')
        self.assertTrue(any(r.path == '/agentone/v3/harness/catalog' for r in self.api.app.routes))
        self.patch = patch.object(self.api, 'store', self.store)
        self.patch.start()
        app = FastAPI()
        app.include_router(make_router(self.store, self.api.user))
        self.client = TestClient(app)
        self.root = '/agentone/v3/harness'

    def tearDown(self):
        self.client.close()
        self.patch.stop()
        if not self.was_loaded:
            sys.modules.pop('provider.api', None)
        self.tmp.cleanup()

    def headers(self, actor='author'):
        return {'Authorization': 'Bearer ' + self.users[actor]['token']}

    def test_authenticated_catalog_and_preview_have_no_resource_writes(self):
        self.assertEqual(self.client.get(self.root + '/catalog').status_code, 401)
        self.assertEqual(self.client.get(self.root + '/catalog', headers=self.headers('viewer')).status_code, 200)
        before = self.store.query('SELECT * FROM owner_grants')
        r = self.client.post(self.root + '/preview', json=declaration(True), headers=self.headers())
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()['binding_state'], 'UNRESOLVED')
        for table in ['conversation_publications', 'infra_providers', 'infra_executions', 'memory_bindings', 'product_receipts']:
            self.assertEqual(self.store.query('SELECT count(*) n FROM ' + table)[0]['n'], 0)
        self.assertEqual(self.store.query('SELECT * FROM owner_grants'), before)

    def test_live_authoring_and_model_permissions_are_required(self):
        for actor in ['viewer', 'no-model']:
            self.assertEqual(self.client.post(self.root + '/preview', json=declaration(True), headers=self.headers(actor)).status_code, 403)
        self.assertEqual(self.client.post(self.root + '/preview', json=declaration(), headers=self.headers('no-model')).status_code, 200)
        with self.store.tx() as con:
            con.execute("DELETE FROM owner_grants WHERE owner='author' AND permission='model:deepseek-anthropic-v1'")
        self.assertEqual(self.client.post(self.root + '/preview', json=declaration(True), headers=self.headers()).status_code, 403)

    def test_http_rejects_stale_catalog_unknown_fields_and_unimplemented_capabilities(self):
        self.assertEqual(self.client.post(self.root + '/preview', json=declaration() | {'catalog_sha256': 'sha256:'+'0'*64}, headers=self.headers()).status_code, 409)
        for extra in [{'owner': 'foreign'}, {'capabilities': [selection('browser', ['call'])]}, {'capabilities': [selection('memory', ['get']) | {'url': 'https://unknown'}]}]:
            self.assertEqual(self.client.post(self.root + '/preview', json=declaration() | extra, headers=self.headers()).status_code, 422)


if __name__ == '__main__':
    unittest.main(verbosity=2)
