"""Registry authorization, immutable metadata, concurrency and additive migration."""
import base64
import concurrent.futures
import hashlib
import importlib
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

from provider.db import Conflict, Store
from provider.infra_registry import InfraRegistry
from provider.products import Denied

PROVIDER = {'name': 'Local lab', 'adapter': 'local-sandbox-v1', 'config_ref': 'local-lab', 'runtime_kinds': ['vm', 'microvm']}
TEMPLATE = {'name': 'browser', 'version': '1', 'runtime_kind': 'microvm', 'purpose': 'browser',
            'image_digest': 'sha256:' + 'a' * 64, 'profile_ref': 'browser-v1', 'network_policy': 'restricted', 'cpu': 1, 'memory_mb': 1024}
USERS = {'operator': {'role': 'user', 'token': 'o' * 40, 'grants': ['platform:manage']},
         'member': {'role': 'user', 'token': 'm' * 40, 'grants': []},
         'legacy-admin': {'role': 'admin', 'token': 'a' * 40, 'grants': []}}


class RegistryCore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.init()
        self.store.seed_users(USERS)
        self.registry = InfraRegistry(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def register(self, key='provider', payload=None):
        return self.registry.create_provider('operator', PROVIDER if payload is None else payload, key)

    def test_explicit_grant_required_for_reads_and_writes(self):
        for actor in ['member', 'legacy-admin']:
            with self.assertRaises(Denied):
                self.registry.providers(actor)
            with self.assertRaises(Denied):
                self.registry.create_provider(actor, PROVIDER, 'denied')
        self.assertEqual(self.store.query('SELECT * FROM infra_providers'), [])
        self.assertEqual(self.store.query('SELECT * FROM infra_registry_audit'), [])

    def test_concurrent_replay_conflict_and_revocation(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(lambda _: self.register(), range(12)))
        self.assertEqual(len({r['id'] for r in results}), 1)
        self.assertEqual(len(self.store.query('SELECT * FROM infra_registry_audit')), 1)
        with self.assertRaises(Conflict):
            self.register(payload=PROVIDER | {'name': 'different'})
        with self.store.tx() as con:
            con.execute("DELETE FROM owner_grants WHERE owner='operator'")
        with self.assertRaises(Denied):
            self.register()

    def test_registration_is_not_health_or_scheduling_and_template_is_immutable(self):
        provider = self.register()
        self.assertEqual((provider['state'], provider['health']), ('REGISTERED', 'UNKNOWN'))
        t = self.registry.create_template('operator', provider['id'], TEMPLATE, 'template')
        self.assertEqual(t['state'], 'DRAFT')
        self.assertEqual(self.registry.create_template('operator', provider['id'], TEMPLATE, 'template'), t)
        with self.assertRaises(Conflict):
            self.registry.create_template('operator', provider['id'], TEMPLATE | {'cpu': 2}, 'new-key')
        other = self.registry.create_template('operator', provider['id'], TEMPLATE | {'version': '2', 'cpu': 2}, 'new-version')
        self.assertNotEqual(other['id'], t['id'])
        self.assertEqual(self.registry.get_template('operator', t['id'])['cpu'], 1)
        self.assertEqual(self.store.query('SELECT * FROM runtime_leases'), [])
        self.assertEqual(self.store.query('SELECT * FROM infra_executions'), [])

    def test_invalid_fields_incompatible_template_and_atomic_rollback(self):
        for change in [{'health': 'HEALTHY'}, {'endpoint': 'http://localhost'}, {'config_ref': '../secret'},
                       {'runtime_kinds': ['vm', 'vm']}, {'runtime_kinds': [True]}, {'name': 'bad\nname'}]:
            with self.assertRaises(ValueError):
                self.register('bad', PROVIDER | change)
        provider = self.register()
        for change in [{'runtime_kind': 'container'}, {'cpu': True}, {'image_digest': 'ubuntu:latest'},
                       {'state': 'READY'}, {'profile_ref': '/tmp/start.sh'}, {'memory_mb': 0}]:
            with self.assertRaises(ValueError):
                self.registry.create_template('operator', provider['id'], TEMPLATE | change, 'bad-template')
        self.assertEqual(self.store.query('SELECT * FROM infra_template_versions'), [])
        self.assertEqual(len(self.store.query('SELECT * FROM infra_registry_receipts')), 1)
        with self.assertRaises(Conflict):
            self.register('duplicate-config')
        self.assertEqual(len(self.store.query('SELECT * FROM infra_providers')), 1)

    def test_schema9_upgrade_is_additive_repeatable_and_never_grants_platform_access(self):
        with self.store.tx() as con:
            for table in ['infra_registry_audit', 'infra_registry_receipts', 'infra_template_versions', 'infra_providers']:
                con.execute('DROP TABLE ' + table)
            con.execute('DELETE FROM schema_version WHERE version=10')
            con.execute("DELETE FROM owner_grants WHERE permission='platform:manage'")
            tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            before = {t: [tuple(r) for r in con.execute('SELECT * FROM ' + t + ' ORDER BY rowid')] for t in tables}
        self.store.init()
        self.store.init()
        with self.store.tx() as con:
            after = {t: [tuple(r) for r in con.execute('SELECT * FROM ' + t + ' ORDER BY rowid')] for t in tables}
        self.assertEqual(before, after)
        self.assertEqual(self.store.query('SELECT max(version) AS version FROM schema_version')[0]['version'], 22)
        self.assertEqual(self.store.query('SELECT * FROM infra_providers'), [])
        with self.assertRaises(Denied):
            self.register()


class RegistryHTTP(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from provider.infra_registry_api import make_router
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name)
        self.store.init()
        self.store.seed_users(USERS)
        # Use the production Bearer dependency with an isolated Store.
        self.api_was_loaded = 'provider.api' in sys.modules
        with patch.dict(os.environ, {'PROVIDER_DATA': self.tmp.name}):
            self.api = importlib.import_module('provider.api')
        self.assertTrue(any(r.path == '/agentone/v3/platform/providers' for r in self.api.app.routes))
        self.store_patch = patch.object(self.api, 'store', self.store)
        self.store_patch.start()
        app = FastAPI()
        app.include_router(make_router(self.store, self.api.user))
        from provider.product_api import make_router as products_router
        app.include_router(products_router(self.store, self.api.user, self.api.detail))
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        self.store_patch.stop()
        if not self.api_was_loaded:
            sys.modules.pop('provider.api', None)
        self.tmp.cleanup()

    def headers(self, actor='operator', key='register'):
        return {'Authorization': 'Bearer ' + USERS[actor]['token'], 'Idempotency-Key': key}

    def test_real_bearer_authorization_and_no_content_admin_bypass(self):
        root = '/agentone/v3/platform'
        self.assertEqual(self.client.get(root + '/providers').status_code, 401)
        for actor in ['member', 'legacy-admin']:
            self.assertEqual(self.client.get(root + '/providers', headers=self.headers(actor)).status_code, 403)
            self.assertEqual(self.client.post(root + '/providers', json=PROVIDER, headers=self.headers(actor)).status_code, 403)
        r = self.client.post(root + '/providers', json=PROVIDER, headers=self.headers())
        self.assertEqual(r.status_code, 201, r.text)
        # Ordinary Provider identity with platform grant still cannot access
        # another owner's private publication, even if it knows the ID.
        from provider.products import Products
        with self.store.tx() as con:
            con.executemany('INSERT INTO owner_grants VALUES(?,?)', [('member', 'register'), ('member', 'publish')])
        products = Products(self.store)
        source = b'print(1)'
        product = products.register('member', {'name': 'private', 'source_b64': base64.b64encode(source).decode(),
            'sha256': hashlib.sha256(source).hexdigest(), 'dependency_profile': 'stdlib-v1'}, 'private')
        publication = products.publish('member', product['id'], {'runtime_kind': 'vm', 'timeout_seconds': 180,
            'memory_operations': [], 'mcp_tools': [], 'model': False}, 'private')
        self.assertEqual(self.client.get('/agentone/v1/products', headers=self.headers()).json(), [])
        private_path = '/agentone/v1/publications/' + publication['id']
        self.assertEqual(self.client.get(private_path, headers=self.headers('member')).status_code, 200)
        self.assertEqual(self.client.get(private_path, headers=self.headers()).status_code, 404)
        self.assertEqual(self.store.query("SELECT role FROM users WHERE id='operator'")[0]['role'], 'user')

    def test_http_validation_replays_and_reference_errors(self):
        root = '/agentone/v3/platform'
        for change in [{'owner': 'member'}, {'health': 'HEALTHY'}, {'adapter': 'arbitrary'}, {'runtime_kinds': ['vm', 'vm']}]:
            self.assertEqual(self.client.post(root + '/providers', json=PROVIDER | change, headers=self.headers()).status_code, 422)
        self.assertEqual(self.client.post(root + '/providers', json=PROVIDER, headers={'Authorization': self.headers()['Authorization']}).status_code, 422)
        r = self.client.post(root + '/providers', json=PROVIDER, headers=self.headers())
        self.assertEqual(r.status_code, 201, r.text)
        self.assertEqual(self.client.post(root + '/providers', json=PROVIDER, headers=self.headers()).json(), r.json())
        ref = r.json()['id']
        path = root + '/providers/' + ref + '/templates'
        for change in [{'cpu': True}, {'memory_mb': '1024'}, {'endpoint': 'https://fake'}, {'image_digest': 'latest'}]:
            self.assertEqual(self.client.post(path, json=TEMPLATE | change, headers=self.headers(key='bad')).status_code, 422)
        t = self.client.post(path, json=TEMPLATE, headers=self.headers(key='template'))
        self.assertEqual(t.status_code, 201, t.text)
        self.assertEqual(self.client.get(root + '/templates/' + t.json()['id'], headers=self.headers()).json(), t.json())
        self.assertEqual(len(self.client.get(path, headers=self.headers()).json()), 1)
        self.assertEqual(self.client.post(root + '/providers/missing/templates', json=TEMPLATE, headers=self.headers()).status_code, 404)
        self.assertEqual(self.client.post(path, json=TEMPLATE | {'cpu': 2}, headers=self.headers(key='template')).status_code, 409)
        with self.store.tx() as con:
            con.execute("DELETE FROM owner_grants WHERE owner='operator'")
        self.assertEqual(self.client.post(path, json=TEMPLATE, headers=self.headers(key='template')).status_code, 403)


if __name__ == '__main__':
    unittest.main(verbosity=2)
