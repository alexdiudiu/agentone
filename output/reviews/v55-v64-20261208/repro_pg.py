"""Run inside preview Pod; creates and drops only one new dedicated test DB.

Never prints DSNs, credentials or business data. Uses the deployed code.
"""
import re
import pg8000.native
from agentone import config
from agentone.product import ProductStore, SCHEMA
from agentone.store import PlatformStore, token_hash
from agentone.capabilities import CapabilityStore
from provider.task_ledger import Ledger, parse_dsn, ensure_test_database

DB = 'codex_review_v64_20261208_test'
ensure_test_database(DB)
params = parse_dsn(config.DB_DSN)
params['database'] = 'postgres'
admin = pg8000.native.Connection(**params)
if admin.run('SELECT 1 FROM pg_database WHERE datname=:d', d=DB):
    raise RuntimeError('review database already exists; refusing to reuse')
admin.run('CREATE DATABASE "' + DB + '"')
print('created fresh dedicated *_test database', flush=True)
try:
    params['database'] = DB
    ledger = Ledger(**params)
    assert ledger.current_database() == DB
    ledger.init_schema()
    store = PlatformStore(ledger)
    store.init()
    product = ProductStore(ledger)
    try:
        product.init()
    except pg8000.exceptions.DatabaseError as exc:
        info = exc.args[0]
        print('fresh ProductStore.init:', info.get('C'), info.get('M'), flush=True)
        assert info.get('C') == '42P01' and 'projects' in info.get('M', '')
    else:
        raise AssertionError('expected forward-reference schema failure')

    # Diagnostic fixture only: create the dependency tables first, then run
    # unmodified ProductStore.init. This is NOT a successful clean bootstrap.
    with ledger._tx(privileged=True) as con:
        for table in ('agent_deployments', 'projects'):
            stmt = next(s for s in SCHEMA.strip().split(';\n')
                        if s.strip().startswith('CREATE TABLE IF NOT EXISTS ' + table + ' ('))
            con.run(stmt)
    product.init()
    caps = CapabilityStore(ledger)
    caps.init()
    owner = store.create_user('codex-v64-review', token_hash('synthetic-review-only'), 'user')
    agent = store.create_agent(owner, 'review-agent', 'container', {})
    version = product.create_version(owner, agent, 'configured', 'container', 'Review')
    pub = product.publish(owner, agent, version['id'])
    mi = product.create_memory_instance(owner, 'review-memory', 'explicit')
    dep = product.deploy(owner, agent, pub['id'], 'review-service', memory_instance_id=mi['id'])
    product.switch_deployment(owner, dep['id'], pub['id'], memory_instance_id=None)
    with ledger._tx() as con:
        bound = con.run('SELECT deployment_id FROM memory_instances WHERE id=:i', i=mi['id'])[0][0]
    assert bound == dep['id']
    print('unbind: latest revision memory=None but instance remains claimed=True', flush=True)
    try:
        product.switch_deployment(owner, dep['id'], pub['id'], memory_instance_id=mi['id'])
        mi2 = product.create_memory_instance(owner, 'review-memory-2', 'explicit')
        product.switch_deployment(owner, dep['id'], pub['id'], memory_instance_id=mi2['id'])
    except Exception as exc:
        print('subsequent switch failed:', type(exc).__name__, flush=True)
        raise
    print('direct A-to-B switch succeeds; null unbind is the defective case', flush=True)
finally:
    # Close only our own test connections before dropping our exact DB.
    for conn in list(getattr(locals().get('ledger'), '_live', ())):
        try:
            conn.close()
        except Exception:
            pass
    admin.run('DROP DATABASE "' + DB + '"')
    admin.close()
    print('removed dedicated review database', flush=True)
