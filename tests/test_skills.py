import concurrent.futures
import hashlib
import importlib
import json
import os
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from provider.agent_domain import Missing, Quota
from provider.db import Conflict
from provider.products import Denied
from provider.skills import Skills
from tests import test_drafts as fixtures


class SkillTests(unittest.TestCase):
    setUp = fixtures.DraftTests.setUp
    tearDown = fixtures.DraftTests.tearDown

    def payload(self):
        return {'name': 'expense-review', 'description': '审核报销时使用，按规则核对并引用出处。', 'instructions': '# 步骤\n核对金额与依据。'}

    def create(self):
        self.skills = Skills(self.store)
        self.skill = self.skills.create('alice', self.payload(), 'create')
        return self.skill

    def published(self):
        self.create()
        return self.skills.publish('alice', self.skill['id'], 0, 'publish')

    def test_versions_are_fixed_and_summaries_exclude_instructions(self):
        grants = self.store.query('SELECT * FROM owner_grants ORDER BY owner,permission')
        old = self.published(); ref = self.skill['id']
        self.skills.update('alice', ref, 0, self.payload() | {'instructions': 'New rule'}, 'update')
        new = self.skills.publish('alice', ref, 1, 'new')
        self.assertEqual(new['version'], 2)
        self.assertEqual(self.skills.version('alice', old['id'])['instructions'], self.payload()['instructions'])
        self.assertNotEqual(new['content_sha256'], old['content_sha256'])
        for summary in self.skills.listing('alice') + self.skills.versions('alice', ref):
            self.assertNotIn('instructions', summary)
            self.assertNotIn('owner', summary)
        for table in ('infra_executions', 'runtime_leases', 'long_memory_namespaces'):
            self.assertEqual(self.store.query('SELECT * FROM ' + table), [])
        self.assertEqual(self.store.query('SELECT * FROM owner_grants ORDER BY owner,permission'), grants)

    def test_cas_and_changed_idempotency_payload_do_not_mutate(self):
        self.create(); ref = self.skill['id']
        self.skills.update('alice', ref, 0, self.payload() | {'instructions': 'next'}, 'update')
        with self.assertRaises(Conflict):
            self.skills.update('alice', ref, 0, self.payload(), 'stale')
        with self.assertRaises(Conflict):
            self.skills.create('alice', self.payload() | {'name': 'different'}, 'create')
        self.assertEqual(self.skills.get('alice', ref)['revision'], 1)

    def test_concurrent_publication_and_replay_produce_one_version(self):
        self.create(); ref = self.skill['id']
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda key: self.skills.publish('alice', ref, 0, key), ('one', 'two')))
        self.assertEqual(results[0], results[1])
        self.assertEqual(self.skills.publish('alice', ref, 0, 'one'), results[0])
        self.assertEqual(len(self.skills.versions('alice', ref)), 1)

    def test_other_owner_and_admin_have_no_content_bypass(self):
        version = self.published()
        self.store.seed_users({'admin': {'role': 'admin', 'token': 'z' * 40, 'grants': ['platform:manage', 'register', 'publish']}})
        for owner in ('bob', 'admin'):
            self.assertEqual(self.skills.listing(owner), [])
            for action in (lambda: self.skills.get(owner, self.skill['id']), lambda: self.skills.document(owner, version['id']),
                           lambda: self.skills.revoke(owner, version['id'], 'revoke')):
                with self.assertRaises(Missing):
                    action()

    def test_revocation_of_permissions_precedes_idempotency_replay(self):
        version = self.published()
        self.skills.revoke('alice', version['id'], 'revoke')
        with self.store.tx() as con:
            con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='publish'")
        with self.assertRaises(Denied):
            self.skills.publish('alice', self.skill['id'], 0, 'publish')
        with self.assertRaises(Denied):
            self.skills.revoke('alice', version['id'], 'revoke')
        with self.store.tx() as con:
            con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='register'")
        with self.assertRaises(Denied):
            self.skills.create('alice', self.payload(), 'create')
        with self.assertRaises(Denied):
            self.skills.document('alice', version['id'])

    def test_archive_retains_history_and_blocks_new_binding_and_publication(self):
        version = self.published(); ref = self.skill['id']
        self.skills.archive('alice', ref, 0, 'archive')
        for action in (lambda: self.skills.update('alice', ref, 1, self.payload(), 'update'),
                       lambda: self.skills.publish('alice', ref, 1, 'new')):
            with self.assertRaises(Conflict):
                action()
        with self.store.tx() as con, self.assertRaises(Conflict):
            self.skills.binding(con, 'alice', version['id'])
        self.assertEqual(self.skills.version('alice', version['id'])['state'], 'ACTIVE')
        self.assertIn('SKILL.md', self.skills.document('alice', version['id'])['path'])

    def test_version_revoke_blocks_new_binding_but_retains_document(self):
        version = self.published()
        with self.store.tx() as con:
            self.assertEqual(self.skills.binding(con, 'alice', version['id'])['content_sha256'], version['content_sha256'])
        revoked = self.skills.revoke('alice', version['id'], 'revoke')
        self.assertEqual(revoked['state'], 'REVOKED')
        self.assertEqual(revoked, self.skills.revoke('alice', version['id'], 'another-key'))
        with self.store.tx() as con, self.assertRaises(Conflict):
            self.skills.binding(con, 'alice', version['id'])
        self.assertEqual(self.skills.document('alice', version['id'])['state'], 'REVOKED')
        # Same-revision publication cannot resurrect a revoked version.
        self.assertEqual(self.skills.publish('alice', self.skill['id'], 0, 'new-key')['state'], 'REVOKED')

    def test_tampered_content_is_rejected_everywhere(self):
        version = self.published()
        with self.store.tx() as con:
            con.execute("UPDATE skill_versions SET instructions='tampered' WHERE id=?", (version['id'],))
        for action in (lambda: self.skills.version('alice', version['id']), lambda: self.skills.document('alice', version['id']),
                       lambda: self.skills.versions('alice', self.skill['id'])):
            with self.assertRaises(Conflict):
                action()
        with self.store.tx() as con, self.assertRaises(Conflict):
            self.skills.binding(con, 'alice', version['id'])

    def test_invalid_names_fields_and_unicode_sizes(self):
        domain = Skills(self.store)
        invalid = [self.payload() | {'name': s} for s in ('../escape', 'Uppercase', '-bad', 'bad-', 'bad--name', '', 'x' * 65)]
        invalid += [self.payload() | {'description': s} for s in ('', ' ', 'line\nallowed-tools: Bash', '\0', 'x' * 1025)]
        invalid += [self.payload() | {'instructions': s} for s in (' ', '\0', '\ud800')]
        invalid += [self.payload() | {'allowed-tools': 'Bash'}, self.payload() | {'owner': 'bob'}]
        for payload in invalid:
            with self.subTest(payload=repr(payload)), self.assertRaises((ValueError, UnicodeError)):
                domain.create('alice', payload, 'invalid')
        with self.assertRaises(Quota):
            domain.create('alice', self.payload() | {'instructions': '中' * 2667}, 'oversize')
        self.assertEqual(domain.listing('alice'), [])

    def test_generated_document_quotes_metadata_and_hashes_exact_bytes(self):
        payload = self.payload() | {'description': '规则 "引号": --- # 值\u0085\u2028\u2029🙂'}
        domain = Skills(self.store); ref = domain.create('alice', payload, 'create')['id']
        version = domain.publish('alice', ref, 0, 'publish'); doc = domain.document('alice', version['id'])
        lines = doc['content'].split('\n')
        self.assertEqual(lines[0], '---'); self.assertEqual(lines[3], '---')
        self.assertEqual(json.loads(lines[2].removeprefix('description: ')), payload['description'])
        self.assertEqual(doc['document_sha256'], hashlib.sha256(doc['content'].encode()).hexdigest())
        self.assertEqual(doc['path'], 'expense-review/SKILL.md')
        self.assertTrue(doc['content'].endswith(payload['instructions']))

    def test_skill_quota_counts_archived_records(self):
        self.create(); self.skills.archive('alice', self.skill['id'], 0, 'archive')
        for i in range(15):
            self.skills.create('alice', self.payload(), 'create-' + str(i))
        with self.assertRaises(Quota):
            self.skills.create('alice', self.payload(), 'overflow')

    def test_version_quota_counts_revoked_records(self):
        self.create(); ref = self.skill['id']
        for i in range(32):
            version = self.skills.publish('alice', ref, i, 'publish-' + str(i))
            self.skills.revoke('alice', version['id'], 'revoke-' + str(i))
            self.skills.update('alice', ref, i, self.payload(), 'update-' + str(i))
        with self.assertRaises(Quota):
            self.skills.publish('alice', ref, 32, 'overflow')

    def test_schema20_upgrade_is_repeatable_and_preserves_old_rows(self):
        with self.store.tx() as con:
            con.execute('DROP TABLE skill_versions'); con.execute('DROP TABLE skills')
            con.execute('DELETE FROM schema_version WHERE version=21')
            tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            before = {t: [tuple(r) for r in con.execute('SELECT * FROM ' + t)] for t in tables}
        self.store.init(); self.store.init()
        with self.store.tx() as con:
            self.assertEqual(before, {t: [tuple(r) for r in con.execute('SELECT * FROM ' + t)] for t in tables})
            self.assertEqual(con.execute('SELECT max(version) FROM schema_version').fetchone()[0], 22)


class SkillsHTTP(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.DraftTests(); self.f.setUp(); self.addCleanup(self.f.tearDown)
        with patch.dict(os.environ, {'PROVIDER_DATA': self.f.tmp.name}):
            api = importlib.import_module('provider.api')
        p = patch.object(api, 'store', self.f.store); p.start(); self.addCleanup(p.stop)
        from provider.skills_api import make_router
        app = FastAPI(); app.include_router(make_router(self.f.store, api.user))
        self.client = TestClient(app); self.addCleanup(self.client.close)
        self.root = '/agentone/v4/skills'
        self.headers = {'Authorization': 'Bearer ' + self.f.users['alice']['token'], 'Idempotency-Key': 'create'}
        self.payload = SkillTests.payload(self)

    def test_authenticated_full_lifecycle_and_cross_owner(self):
        self.assertEqual(self.client.get(self.root).status_code, 401)
        response = self.client.post(self.root, json=self.payload, headers=self.headers)
        self.assertEqual(response.status_code, 201, response.text); ref = response.json()['id']
        response = self.client.post(self.root + '/' + ref + '/versions', json={'expected_revision': 0}, headers=self.headers)
        self.assertEqual(response.status_code, 201, response.text); vid = response.json()['id']
        path = self.root + '/versions/' + vid
        self.assertEqual(self.client.get(path + '/document', headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(path, headers={'Authorization': 'Bearer ' + self.f.users['bob']['token']}).status_code, 404)
        response = self.client.post(path + '/revoke', json={}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['state'], 'REVOKED')

    def test_strict_fields_revision_and_missing_key(self):
        for payload in (self.payload | {'allowed-tools': 'Bash'}, self.payload | {'owner': 'bob'}, self.payload | {'name': '../bad'}):
            self.assertEqual(self.client.post(self.root, json=payload, headers=self.headers).status_code, 422)
        self.assertEqual(self.client.post(self.root, json=self.payload, headers={'Authorization': self.headers['Authorization']}).status_code, 422)
        ref = self.client.post(self.root, json=self.payload, headers=self.headers).json()['id']
        for expected in (True, -1, '0', 2**63):
            self.assertEqual(self.client.post(self.root + '/' + ref + '/versions', json={'expected_revision': expected}, headers=self.headers).status_code, 422)
