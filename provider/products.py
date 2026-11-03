"""Private product publications. Compound mutations commit once, including replay receipts."""
import contextlib
import hashlib
import json
import re
import time
import uuid

from .agent_domain import AgentDomain, Missing, Quota, PROTOCOL, packed
from .capabilities import Capabilities
from .db import Conflict
from .sessions import Sessions

SCHEMA = '''
CREATE TABLE IF NOT EXISTS owner_grants(owner TEXT NOT NULL REFERENCES users(id),permission TEXT NOT NULL,PRIMARY KEY(owner,permission));
CREATE TABLE IF NOT EXISTS agent_products(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,asset_id TEXT NOT NULL REFERENCES agent_assets(id),version_id TEXT NOT NULL REFERENCES agent_versions(id),created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS product_publications(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),product_id TEXT NOT NULL REFERENCES agent_products(id),revision_id TEXT NOT NULL REFERENCES agent_service_revisions(id),session_id TEXT NOT NULL REFERENCES agent_sessions(id),memory_id TEXT REFERENCES memory_namespaces(id),policy_json TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS product_receipts(owner TEXT NOT NULL REFERENCES users(id),operation TEXT NOT NULL,idem_key TEXT NOT NULL,request_hash TEXT NOT NULL,response_json TEXT NOT NULL,PRIMARY KEY(owner,operation,idem_key));
'''
PERMISSIONS = {'register', 'publish', 'invoke', 'workspace_write', 'model:deepseek-anthropic-v1', 'platform:manage', 'capability:browser', 'capability:code', 'capability:mcp_remote', 'memory:read', 'memory:write', 'capability:knowledge', 'capability:business_mcp'}


class Denied(Exception):
    pass


def require(con, owner, permission):
    if not con.execute('SELECT 1 FROM owner_grants WHERE owner=? AND permission=?', (owner, permission)).fetchone():
        raise Denied('Permission not granted')


class TransactionStore:
    """Only used synchronously inside one outer transaction; no nested commits/connections."""
    def __init__(self, con, store=None):
        self.con = con
        self.store = store

    def submit_in_tx(self, con, *args):
        return self.store.submit_in_tx(con, *args)

    def admission_reason(self, *args):
        return self.store.admission_reason(*args)

    @contextlib.contextmanager
    def tx(self):
        yield self.con


class Products:
    def __init__(self, store):
        self.store = store

    def mutation(self, owner, operation, key, payload, permission, action, *, also_require=()):
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', key):
            raise ValueError('Invalid idempotency key')
        digest = hashlib.sha256(packed(payload, 45000).encode()).hexdigest()
        with self.store.tx() as con:
            require(con, owner, permission)
            for additional in also_require:require(con,owner,additional)
            row = con.execute('SELECT * FROM product_receipts WHERE owner=? AND operation=? AND idem_key=?', (owner, operation, key)).fetchone()
            if row:
                if row['request_hash'] != digest:
                    raise Conflict('Idempotency key reused with different content')
                return json.loads(row['response_json'])
            result = action(con)
            con.execute('INSERT INTO product_receipts VALUES(?,?,?,?,?)', (owner, operation, key, digest, packed(result)))
            return result

    def register(self, owner, payload, key):
        def action(con):
            AgentDomain.quota(con, 'agent_products', owner, 4)
            domain = AgentDomain(TransactionStore(con))
            asset = domain.asset(owner, payload['name'])
            version = domain.version(owner, asset['id'], payload['source_b64'], payload['sha256'], PROTOCOL, payload['dependency_profile'])
            ref = 'agent-' + uuid.uuid4().hex
            con.execute('INSERT INTO agent_products VALUES(?,?,?,?,?,?)', (ref, owner, payload['name'], asset['id'], version['id'], time.time()))
            return self.product(con, owner, ref)
        return self.mutation(owner, 'register', key, payload, 'register', action)

    @staticmethod
    def product(con, owner, ref):
        row = AgentDomain.owned(con, 'agent_products', ref, owner)
        version = AgentDomain.owned(con, 'agent_versions', row['version_id'], owner)
        return {k: row[k] for k in ('id', 'name', 'version_id', 'created_at')} | {
            'sha256': version['sha256'], **AgentDomain.version_dependency(con, version['id'])}

    def list(self, owner):
        with self.store.tx() as con:
            return [self.product(con, owner, x[0]) for x in con.execute('SELECT p.id FROM agent_products p JOIN agent_versions v ON v.id=p.version_id WHERE p.owner=? AND v.protocol=? ORDER BY p.created_at DESC', (owner, PROTOCOL)).fetchall()]

    @staticmethod
    def publication_quota(con, owner):
        count = con.execute('SELECT (SELECT count(*) FROM product_publications WHERE owner=?) + (SELECT count(*) FROM conversation_publications WHERE owner=?)', (owner, owner)).fetchone()[0]
        if count >= 8:
            raise Quota('Owner publication quota exceeded')

    def publish(self, owner, ref, payload, key):
        def action(con):
            product = self.product(con, owner, ref)
            version = AgentDomain.owned(con, 'agent_versions', product['version_id'], owner)
            if version['protocol'] != PROTOCOL:
                raise ValueError('Conversation versions require v2 publishing')
            self.publication_quota(con, owner)
            view = TransactionStore(con)
            domain = AgentDomain(view)
            workspace = domain.workspace(owner, product['name'])
            memory = Capabilities(view).create(owner, product['name']) if payload['memory_operations'] else None
            session = Sessions(view).create(owner, product['name'], workspace['id'])
            kind = payload['runtime_kind']
            revision = domain.revision(owner, product['version_id'], workspace['id'], {
                'runtime_kind': kind, 'required_isolation': 'any' if kind == 'container' else 'dedicated_kernel',
                'timeout_seconds': payload['timeout_seconds']},
                {'namespace_id': memory['id'], 'operations': payload['memory_operations']} if memory else None,
                {'server_id': 'runtime-docs-v1', 'tools': payload['mcp_tools']} if payload['mcp_tools'] else None,
                {'connection_id': 'deepseek-anthropic-v1'} if payload['model'] else None)
            pub = 'pub-' + uuid.uuid4().hex
            con.execute('INSERT INTO product_publications VALUES(?,?,?,?,?,?,?,?)', (
                pub, owner, ref, revision['id'], session['id'], memory['id'] if memory else None, packed(payload), time.time()))
            return self.publication(con, owner, pub)
        return self.mutation(owner, 'publish:' + ref, key, payload, 'publish', action)

    @staticmethod
    def publication(con, owner, ref):
        row = AgentDomain.owned(con, 'product_publications', ref, owner)
        product = Products.product(con, owner, row['product_id'])
        revision = AgentDomain.owned(con, 'agent_service_revisions', row['revision_id'], owner)
        return {k: row[k] for k in ('id', 'product_id', 'session_id', 'memory_id', 'created_at')} | {
            'name': product['name'], 'version_id': product['version_id'], 'sha256': product['sha256'],
            'workspace_id': revision['workspace_id'], 'policy': json.loads(row['policy_json'])}

    def publications(self, owner):
        with self.store.tx() as con:
            return [self.publication(con, owner, x[0]) for x in con.execute('SELECT id FROM product_publications WHERE owner=? ORDER BY created_at DESC', (owner,)).fetchall()]

    def get(self, owner, ref):
        with self.store.tx() as con:
            pub = self.publication(con, owner, ref)
            executions = [dict(x) for x in con.execute("SELECT id,state,created_at FROM infra_executions WHERE user_id=? AND json_extract(request_json,'$._agent.session_id')=? ORDER BY created_at DESC,id DESC LIMIT 20", (owner, pub['session_id']))]
            view = TransactionStore(con)
            return pub | {'workspace': AgentDomain(view).get_workspace(owner, pub['workspace_id']),
                'memory': Capabilities(view).get(owner, pub['memory_id']) if pub['memory_id'] else None,
                'executions': executions}

    def submit(self, owner, ref, payload, key):
        # Namespace keys by publication; the Provider remains authoritative for the original body.
        if not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', key):
            raise ValueError('Invalid idempotency key')
        with self.store.tx() as con:
            require(con, owner, 'invoke')
            pub = AgentDomain.owned(con, 'product_publications', ref, owner)
            scoped = 'product:' + hashlib.sha256((ref + ':' + key).encode()).hexdigest()
            return AgentDomain(TransactionStore(con, self.store)).submit(owner, pub['revision_id'], payload['expected_workspace_revision'], payload['input'], scoped, pub['session_id'])

    def upload_csv(self, owner, ref, payload, key):
        import base64
        raw = payload['csv_text'].encode('utf-8')
        if not 0 < len(raw) <= 12000 or b'\x00' in raw:
            raise ValueError('CSV must be 1-12000 UTF-8 bytes, no NUL')
        def action(con):
            pub = self.publication(con, owner, ref)
            domain = AgentDomain(TransactionStore(con))
            workspace = domain.get_workspace(owner, pub['workspace_id'])
            files = workspace['files'] | {'data.csv': base64.b64encode(raw).decode()}
            result = domain.update_workspace(owner, workspace['id'], payload['expected_workspace_revision'], files)
            return {'workspace_id': workspace['id'], 'revision': result['revision'], 'csv_sha256': hashlib.sha256(raw).hexdigest(), 'bytes': len(raw)}
        return self.mutation(owner, 'csv:' + ref, key, payload, 'workspace_write', action)

    def checked(self, owner, ref, eid):
        with self.store.tx() as con:
            pub = AgentDomain.owned(con, 'product_publications', ref, owner)
            row = con.execute("SELECT 1 FROM infra_executions WHERE id=? AND user_id=? AND json_extract(request_json,'$._agent.session_id')=?", (eid, owner, pub['session_id'])).fetchone()
            if row is None:
                raise Missing('Execution not found in publication')
