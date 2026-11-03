"""Infrastructure metadata only; registration never authorizes scheduling."""
import hashlib
import json
import re
import sqlite3
import time
import uuid

from .agent_domain import Missing, Quota, packed
from .db import Conflict
from .products import require

PERMISSION = 'platform:manage'
KINDS = {'container', 'microvm', 'vm'}
SCHEMA = '''
CREATE TABLE IF NOT EXISTS infra_providers(
 id TEXT PRIMARY KEY,name TEXT NOT NULL,adapter TEXT NOT NULL,config_ref TEXT NOT NULL UNIQUE,
 runtime_kinds_json TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('REGISTERED','ACTIVE','DRAINING','DISABLED')),
 health TEXT NOT NULL CHECK(health IN ('UNKNOWN','HEALTHY','UNHEALTHY')),created_by TEXT NOT NULL REFERENCES users(id),created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS infra_template_versions(
 id TEXT PRIMARY KEY,provider_id TEXT NOT NULL REFERENCES infra_providers(id),name TEXT NOT NULL,
 version TEXT NOT NULL,runtime_kind TEXT NOT NULL,purpose TEXT NOT NULL,image_digest TEXT NOT NULL,
 profile_ref TEXT NOT NULL,network_policy TEXT NOT NULL,cpu INTEGER NOT NULL,memory_mb INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('DRAFT','READY','RETIRED')),created_by TEXT NOT NULL REFERENCES users(id),created_at REAL NOT NULL,
 UNIQUE(provider_id,name,version));
CREATE TABLE IF NOT EXISTS infra_registry_receipts(
 actor TEXT NOT NULL REFERENCES users(id),operation TEXT NOT NULL,idem_key TEXT NOT NULL,
 request_hash TEXT NOT NULL,response_json TEXT NOT NULL,PRIMARY KEY(actor,operation,idem_key));
CREATE TABLE IF NOT EXISTS infra_registry_audit(
 seq INTEGER PRIMARY KEY,actor TEXT NOT NULL REFERENCES users(id),action TEXT NOT NULL,
 resource_id TEXT NOT NULL,created_at REAL NOT NULL);
'''


def identifier(prefix):
    return prefix + '-' + uuid.uuid4().hex


def text_field(value, *, label=False):
    if not isinstance(value, str) or not re.fullmatch(
        r'[^\x00-\x1f\x7f]{1,80}' if label else r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}', value
    ) or value != value.strip():
        raise ValueError('Invalid registry text field')
    return value


class InfraRegistry:
    def __init__(self, store):
        self.store = store

    @staticmethod
    def provider(con, ref):
        row = con.execute('SELECT * FROM infra_providers WHERE id=?', (ref,)).fetchone()
        if row is None:
            raise Missing('Provider not found')
        result = dict(row)
        result['runtime_kinds'] = json.loads(result.pop('runtime_kinds_json'))
        InfraRegistry.with_control(con, result)
        return result

    @staticmethod
    def template(con, ref):
        row = con.execute('SELECT * FROM infra_template_versions WHERE id=?', (ref,)).fetchone()
        if row is None:
            raise Missing('Template not found')
        result = dict(row)
        InfraRegistry.with_control(con, result)
        return result

    @staticmethod
    def with_control(con, result):
        row = con.execute('SELECT revision,checked_at,report_json FROM infra_registry_control WHERE resource_id=?', (result['id'],)).fetchone()
        result.update(revision=row['revision'] if row else 0, checked_at=row['checked_at'] if row else None,
                      verification=json.loads(row['report_json']) if row else {})

    def mutation(self, actor, operation, key, payload, action):
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', key):
            raise ValueError('Invalid idempotency key')
        digest = hashlib.sha256(packed(payload, 4096).encode()).hexdigest()
        with self.store.tx() as con:
            require(con, actor, PERMISSION)
            old = con.execute('SELECT * FROM infra_registry_receipts WHERE actor=? AND operation=? AND idem_key=?',
                              (actor, operation, key)).fetchone()
            if old:
                if old['request_hash'] != digest:
                    raise Conflict('Idempotency key reused with different content')
                return json.loads(old['response_json'])
            try:
                result = action(con)
            except sqlite3.IntegrityError:
                raise Conflict('Registry resource already exists or reference changed') from None
            con.execute('INSERT INTO infra_registry_receipts VALUES(?,?,?,?,?)',
                        (actor, operation, key, digest, packed(result)))
            con.execute('INSERT INTO infra_registry_audit(actor,action,resource_id,created_at) VALUES(?,?,?,?)',
                        (actor, operation.split(':')[0], result['id'], time.time()))
            return result

    def create_provider(self, actor, payload, key):
        def action(con):
            if type(payload) is not dict or set(payload) != {'name', 'adapter', 'config_ref', 'runtime_kinds'}:
                raise ValueError('Invalid Provider fields')
            text_field(payload['name'], label=True)
            text_field(payload['config_ref'])
            if payload['adapter'] != 'local-sandbox-v1':
                raise ValueError('Unsupported Provider adapter')
            kinds = payload['runtime_kinds']
            if type(kinds) is not list or not 1 <= len(kinds) <= 3 or any(type(x) is not str or x not in KINDS for x in kinds) or len(set(kinds)) != len(kinds):
                raise ValueError('Invalid runtime kinds')
            if con.execute('SELECT count(*) FROM infra_providers').fetchone()[0] >= 100:
                raise Quota('Provider registry capacity exceeded')
            ref = identifier('provider')
            con.execute("INSERT INTO infra_providers VALUES(?,?,?,?,?,'REGISTERED','UNKNOWN',?,?)",
                        (ref, payload['name'], payload['adapter'], payload['config_ref'], packed(sorted(kinds)), actor, time.time()))
            return self.provider(con, ref)
        return self.mutation(actor, 'provider-register', key, payload, action)

    def create_template(self, actor, provider_id, payload, key):
        def action(con):
            expected = {'name', 'version', 'runtime_kind', 'purpose', 'image_digest', 'profile_ref', 'network_policy', 'cpu', 'memory_mb'}
            if type(payload) is not dict or set(payload) != expected:
                raise ValueError('Invalid template fields')
            for field in ('name', 'version', 'profile_ref'):
                text_field(payload[field])
            provider = self.provider(con, provider_id)
            if payload['runtime_kind'] not in provider['runtime_kinds']:
                raise ValueError('Template runtime kind is not supported by Provider')
            if payload['purpose'] not in ('agent', 'browser', 'code') or payload['network_policy'] not in ('none', 'restricted'):
                raise ValueError('Invalid template capability policy')
            if type(payload['image_digest']) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}', payload['image_digest']):
                raise ValueError('An immutable image digest is required')
            for field, low, high in [('cpu', 1, 64), ('memory_mb', 128, 262144)]:
                if type(payload[field]) is not int or not low <= payload[field] <= high:
                    raise ValueError('Invalid template resource limit')
            if con.execute('SELECT count(*) FROM infra_template_versions WHERE provider_id=?', (provider_id,)).fetchone()[0] >= 200:
                raise Quota('Template registry capacity exceeded')
            ref = identifier('template')
            con.execute("INSERT INTO infra_template_versions VALUES(?,?,?,?,?,?,?,?,?,?,?,'DRAFT',?,?)",
                        (ref, provider_id, *(payload[f] for f in ('name', 'version', 'runtime_kind', 'purpose', 'image_digest', 'profile_ref', 'network_policy', 'cpu', 'memory_mb')), actor, time.time()))
            return self.template(con, ref)
        return self.mutation(actor, 'template-register:' + provider_id, key, payload, action)

    def providers(self, actor):
        with self.store.tx() as con:
            require(con, actor, PERMISSION)
            return [self.provider(con, row[0]) for row in con.execute('SELECT id FROM infra_providers ORDER BY created_at,id LIMIT 100').fetchall()]

    def get_provider(self, actor, ref):
        with self.store.tx() as con:
            require(con, actor, PERMISSION)
            return self.provider(con, ref)

    def templates(self, actor, provider_id):
        with self.store.tx() as con:
            require(con, actor, PERMISSION)
            self.provider(con, provider_id)
            return [self.template(con, row[0]) for row in con.execute('SELECT id FROM infra_template_versions WHERE provider_id=? ORDER BY created_at,id LIMIT 200', (provider_id,)).fetchall()]

    def get_template(self, actor, ref):
        with self.store.tx() as con:
            require(con, actor, PERMISSION)
            return self.template(con, ref)
