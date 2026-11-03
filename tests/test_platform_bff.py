import io
import json
import secrets
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from console.accounts import Accounts
from console.v2_app import create_app
from console.v2_client import OwnerClient
from provider.db import Store
from provider.infra_registry_api import make_router


class PlatformBFFTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.store = Store(root / 'provider')
        self.store.init()
        self.records = {name: {'role': 'user', 'token': secrets.token_urlsafe(32), 'grants': grants}
                        for name, grants in [('operator', ['platform:manage']), ('developer', ['platform:manage']), ('ungranted', [])]}
        self.store.seed_users(self.records)
        provider = FastAPI()
        def authenticate(authorization: str = Header(default='')):
            import hashlib
            digest = hashlib.sha256(authorization.removeprefix('Bearer ').encode()).hexdigest()
            rows = self.store.query('SELECT id,role FROM users WHERE token_hash=?', (digest,))
            if not authorization.startswith('Bearer ') or not rows:
                raise HTTPException(401)
            return rows[0]
        provider.include_router(make_router(self.store, authenticate))
        self.upstream = TestClient(provider)
        self.lose_response = False
        self.calls = []
        def transport(path, method, payload, headers):
            self.calls.append((path, method))
            r = self.upstream.request(method, path, json=payload, headers=headers)
            if r.status_code >= 400:
                raise HTTPError('http://loopback.invalid', r.status_code, 'private error', {}, io.BytesIO(r.content))
            if self.lose_response:
                self.lose_response = False
                raise ConnectionError('response lost after commit')
            return r.json()
        credentials = root / 'users.json'
        credentials.write_text(json.dumps(self.records))
        self.accounts = Accounts(root / 'identity')
        self.password = secrets.token_urlsafe(24)
        for name in self.records:
            self.accounts.create(name, self.password, name, 'developer' if name == 'developer' else 'admin')
        self.app = create_app(self.accounts, ('https://console.test',), client=OwnerClient(credentials, transport))
        self.clients, self.headers = {}, {}
        for name in self.records:
            client = TestClient(self.app, base_url='https://console.test')
            r = client.post('/console/v2/api/login', json={'username': name, 'password': self.password}, headers={'Origin': 'https://console.test'})
            self.assertEqual(r.status_code, 200)
            self.clients[name] = client
            self.headers[name] = {'Origin': 'https://console.test', 'X-CSRF-Token': r.json()['csrf'], 'Idempotency-Key': 'register'}
        self.payload = {'name': 'Lab', 'adapter': 'local-sandbox-v1', 'config_ref': 'local-lab', 'runtime_kinds': ['container']}
        self.root = '/console/v2/api/platform'

    def tearDown(self):
        for client in self.clients.values():
            client.close()
        self.upstream.close()
        self.tmp.cleanup()

    def test_console_role_and_provider_grant_are_independent(self):
        self.assertEqual(self.clients['developer'].get(self.root + '/providers').status_code, 403)
        self.assertEqual(self.clients['ungranted'].get(self.root + '/providers').status_code, 403)
        self.assertEqual(self.clients['operator'].get(self.root + '/configuration').status_code, 200)
        for actor in ['developer', 'ungranted']:
            r = self.clients[actor].post(self.root + '/providers', json=self.payload, headers=self.headers[actor])
            self.assertEqual(r.status_code, 403)
        self.assertEqual(self.store.query('SELECT * FROM infra_providers'), [])

    def test_csrf_route_allowlist_and_identity_fields(self):
        client = self.clients['operator']
        self.assertEqual(client.post(self.root + '/providers', json=self.payload, headers={'Origin': 'https://console.test'}).status_code, 403)
        for path in ['/executions', '/providers?all=true', '/configuration/actions']:
            self.assertEqual(client.post(self.root + path, json={}, headers=self.headers['operator']).status_code, 404)
        for field in ['owner', 'token', 'role']:
            self.assertEqual(client.post(self.root + '/providers', json=self.payload | {field: 'bad'}, headers=self.headers['operator']).status_code, 422)

    def test_lost_response_recovers_original_platform_request_across_new_session(self):
        client = self.clients['operator']
        self.lose_response = True
        r = client.post(self.root + '/providers', json=self.payload, headers=self.headers['operator'])
        self.assertEqual(r.status_code, 503)
        self.assertEqual(len(self.store.query('SELECT * FROM infra_providers')), 1)
        pending = client.get(self.root + '/requests').json()
        self.assertEqual(len(pending), 1)
        # Separate from conversation submission recovery.
        self.assertEqual(client.get('/console/v2/api/requests').json(), [])
        self.assertEqual(self.clients['ungranted'].get(self.root + '/requests').json(), [])
        client.post('/console/v2/api/logout', json={}, headers=self.headers['operator'])
        login = client.post('/console/v2/api/login', json={'username': 'operator', 'password': self.password}, headers={'Origin': 'https://console.test'})
        headers = self.headers['operator'] | {'X-CSRF-Token': login.json()['csrf']}
        self.assertEqual(client.get(self.root + '/requests').json(), pending)
        confirm = client.post(self.root + '/requests/register/confirm', json={}, headers=headers)
        self.assertEqual(confirm.status_code, 200, confirm.text)
        self.assertEqual(len(self.store.query('SELECT * FROM infra_registry_audit')), 1)
        self.assertEqual(client.post(self.root + '/requests/register/ack', json={}, headers=headers).status_code, 200)
        self.assertEqual(client.get(self.root + '/requests').json(), [])

    def test_grant_revocation_blocks_original_request_confirmation(self):
        client = self.clients['operator']
        self.lose_response = True
        client.post(self.root + '/providers', json=self.payload, headers=self.headers['operator'])
        with self.store.tx() as con:
            con.execute("DELETE FROM owner_grants WHERE owner='operator'")
        r = client.post(self.root + '/requests/register/confirm', json={}, headers=self.headers['operator'])
        self.assertEqual(r.status_code, 403)


if __name__ == '__main__':
    unittest.main(verbosity=2)
