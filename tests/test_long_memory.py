"""Long-term Memory authority, CAS, replay and additive compatibility."""
import base64
import concurrent.futures
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from provider.agent_domain import Missing, Quota
from provider.conversations import Conversations
from provider.db import Conflict, Store
from provider.long_memory import LongMemory
from provider.products import Denied


class LongMemoryCore(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=Store(self.tmp.name);self.store.init();self.memory=LongMemory(self.store)
        self.users={n:{'role':'user','token':n*40,'grants':['register','publish','invoke','workspace_write','memory:read','memory:write']} for n in ('alice','bob')}
        self.users['admin']={'role':'admin','token':'z'*40,'grants':['platform:manage']}
        self.store.seed_users(self.users);self.domain=Conversations(self.store)
        source=b'print(1)';self.registration={'name':'Memory Agent','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external'}
        self.agent=self.domain.register('alice',self.registration,'a')['id']
        self.other=self.domain.register('alice',self.registration,'b')['id']
        self.bob=self.domain.register('bob',self.registration,'a')['id']
    def create(self,agent=None):return self.memory.create('alice',agent or self.agent,'create')
    def put(self,key='fact',value='secret-value',rev=0,idem='put'):
        return self.memory.put('alice',self.agent,key,value,rev,idem)
    def test_scope_is_agent_not_version_and_never_auto_created(self):
        self.assertEqual(self.store.query('SELECT * FROM long_memory_namespaces'),[])
        a=self.create();self.assertEqual(a,self.memory.create('alice',self.agent,'retry'))
        b=self.create(self.other);self.assertNotEqual(a['id'],b['id']);self.put()
        self.assertFalse(self.memory.get('alice',self.other,'fact')['found'])
        for agent in (self.agent,self.other):
            with self.assertRaises(Missing):self.memory.info('bob',agent)
        with self.store.tx() as con:
            con.execute('UPDATE agent_products SET name=? WHERE id=?',('New revision name',self.agent))
        self.assertEqual(self.memory.info('alice',self.agent)['id'],a['id'])
    def test_independent_permissions_and_replay_rechecks_current_authority(self):
        with self.assertRaises(Denied):self.memory.create('admin',self.agent,'admin')
        self.create();receipt=self.put()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='memory:read'")
        with self.assertRaises(Denied):self.memory.get('alice',self.agent,'fact')
        self.assertEqual(self.put(),receipt) # write permission alone returns no private value
        self.assertNotIn('value',receipt)
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='memory:write'")
        with self.assertRaises(Denied):self.put()
        with self.assertRaises(Denied):self.memory.delete('alice',self.agent,'fact',1,'delete')
    def test_cas_delete_replay_and_deliberate_recreation(self):
        self.create();first=self.put()
        self.assertEqual(first,self.put())
        with self.assertRaises(Conflict):self.put(value='stale',idem='stale')
        deleted=self.memory.delete('alice',self.agent,'fact',1,'delete');self.assertEqual(deleted['applied_revision'],2)
        current=self.memory.get('alice',self.agent,'fact');self.assertEqual(current['state'],'DELETED');self.assertNotIn('value',current)
        self.assertEqual(self.put(),first);self.assertEqual(self.memory.get('alice',self.agent,'fact')['state'],'DELETED')
        with self.assertRaises(Conflict):self.put(value='old',rev=1,idem='old-version')
        self.assertEqual(self.put(value='new',rev=2,idem='explicit-recreate')['applied_revision'],3)
        self.assertEqual(self.memory.get('alice',self.agent,'fact')['value'],'new')
    def test_delete_absent_key_leaves_tombstone_and_idempotency_is_cross_operation(self):
        self.create();self.memory.delete('alice',self.agent,'missing',0,'delete')
        self.assertEqual(self.memory.get('alice',self.agent,'missing')['revision'],1)
        with self.assertRaises(Conflict):self.put(key='missing',idem='new')
        with self.assertRaises(Conflict):self.put(key='different',idem='delete')
    def test_two_concurrent_expected_versions_only_one_commits(self):
        self.create()
        def write(n):
            try:return self.put(value=n,idem='concurrent-'+str(n))['applied_revision']
            except Conflict:return 'conflict'
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(write,[1,2]))
        self.assertCountEqual(results,[1,'conflict'])
        self.assertEqual(len(self.store.query('SELECT * FROM long_memory_receipts')),1)
        self.assertEqual(len(self.store.query('SELECT * FROM long_memory_audit')),1)
    def test_value_and_storage_limits_rollback_receipts_and_keep_delete_available(self):
        self.create()
        for i in range(32):self.put(key='k'+str(i),value=i,idem='k'+str(i))
        with self.assertRaises(Quota):self.put(key='over',idem='over')
        with self.assertRaises(Quota):self.put(key='huge',value='汉'*1024,idem='huge')
        self.assertEqual(len(self.store.query('SELECT * FROM long_memory_receipts')),32)
        self.memory.delete('alice',self.agent,'k0',1,'delete')
        self.put(key='replacement',idem='replacement')
        self.assertEqual(self.memory.info('alice',self.agent)['active_records'],32)
    def test_pagination_deleted_filter_and_metadata_only_receipts(self):
        self.create()
        for key in ('a','b','c'):self.put(key=key,idem=key)
        self.memory.delete('alice',self.agent,'b',1,'delete')
        first=self.memory.listing('alice',self.agent,limit=1)
        self.assertEqual(first['records'][0]['key'],'a');self.assertEqual(first['next_after'],'a')
        second=self.memory.listing('alice',self.agent,after='a',limit=1)
        self.assertEqual(second['records'][0]['key'],'c');self.assertIsNone(second['next_after'])
        self.assertEqual(len(self.memory.listing('alice',self.agent,include_deleted=True)['records']),3)
        rows=json.dumps(self.store.query('SELECT * FROM long_memory_receipts')+self.store.query('SELECT * FROM long_memory_audit'))
        self.assertNotIn('secret-value',rows)
        self.assertEqual(self.memory.get('alice',self.agent,'a')['writer_kind'],'owner')
        self.assertIsNone(self.memory.get('alice',self.agent,'a')['source_execution_id'])
    def test_history_does_not_permanently_disable_namespace(self):
        ns=self.create()
        with self.store.tx() as con:
            con.executemany("INSERT INTO long_memory_audit(namespace_id,key,operation,revision,writer_kind,writer_id,created_at) VALUES(?,'historical','put',1,'owner','alice',0)",[(ns['id'],)]*4096)
        self.put();self.assertTrue(self.memory.get('alice',self.agent,'fact')['found'])
    def test_read_only_cannot_mutate_or_create(self):
        self.create();self.put()
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='memory:write'")
        self.assertEqual(self.memory.get('alice',self.agent,'fact')['value'],'secret-value')
        with self.assertRaises(Denied):self.put(value='changed',rev=1,idem='write')
        with self.assertRaises(Denied):self.create(self.other)
    def test_tombstone_capacity_blocks_new_keys_without_blocking_existing_delete(self):
        ns=self.create();self.put()
        with self.store.tx() as con:
            con.executemany("INSERT INTO long_memory_records VALUES(?,?,NULL,1,'DELETED','owner','alice',NULL,NULL,0,0)",[(ns['id'],'deleted-'+str(i)) for i in range(255)])
        with self.assertRaises(Quota):self.put(key='extra',idem='extra')
        self.memory.delete('alice',self.agent,'fact',1,'forget-existing')
        self.assertEqual(self.memory.info('alice',self.agent)['keys_including_deleted'],256)
        self.assertEqual(self.memory.info('alice',self.agent)['active_records'],0)
    def test_invalid_revision_and_inputs_do_not_mutate(self):
        self.create()
        for rev in (-1,True,1.5,2**63-1):
            with self.assertRaises(ValueError):self.put(rev=rev)
        for key in ('','a/b','x'*65):
            with self.assertRaises(ValueError):self.put(key=key)
        with self.assertRaises(ValueError):self.put(value=float('nan'))
        self.assertEqual(self.store.query('SELECT * FROM long_memory_records'),[])
    def test_deleted_agent_preserves_read_and_forget_but_refuses_new_writes(self):
        self.create();self.put()
        with self.store.tx() as con:con.execute("INSERT INTO product_lifecycle VALUES(?, 'alice','DELETED')",(self.agent,))
        self.assertEqual(self.memory.get('alice',self.agent,'fact')['value'],'secret-value')
        with self.assertRaises(Conflict):self.put(value='new',rev=1,idem='new')
        with self.assertRaises(Conflict):self.create()
        self.memory.delete('alice',self.agent,'fact',1,'delete')
        self.assertEqual(self.memory.get('alice',self.agent,'fact')['state'],'DELETED')
    def test_additive_schema16_upgrade_repeatable_and_does_not_promote_session_memory(self):
        from provider.capabilities import Capabilities
        legacy=Capabilities(self.store).create('alice','legacy-session')
        with self.store.tx() as con:
            con.execute('INSERT INTO memory_documents VALUES(?,?,?)',(legacy['id'],'old','"legacy-value"'))
            for t in ('long_memory_audit','long_memory_receipts','long_memory_records','long_memory_namespaces'):con.execute('DROP TABLE '+t)
            con.execute('DELETE FROM schema_version WHERE version=17')
            tables=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            before={t:[tuple(r) for r in con.execute('SELECT * FROM '+t)] for t in tables}
        self.store.init();self.store.init()
        with self.store.tx() as con:after={t:[tuple(r) for r in con.execute('SELECT * FROM '+t)] for t in tables}
        self.assertEqual(before,after);self.assertEqual(self.store.query('SELECT * FROM long_memory_namespaces'),[])
        self.assertEqual(self.store.query('SELECT max(version) n FROM schema_version')[0]['n'],22)


class LongMemoryHTTP(unittest.TestCase):
    def setUp(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from provider.long_memory_api import make_router
        LongMemoryCore.setUp(self)
        loaded='provider.api' in sys.modules
        with patch.dict(os.environ,{'PROVIDER_DATA':self.tmp.name}):self.api=importlib.import_module('provider.api')
        if not loaded:self.addCleanup(lambda:sys.modules.pop('provider.api',None))
        patcher=patch.object(self.api,'store',self.store);patcher.start();self.addCleanup(patcher.stop)
        app=FastAPI();app.include_router(make_router(self.store,self.api.user));self.client=TestClient(app);self.addCleanup(self.client.close)
        self.root='/agentone/v3/agents/'+self.agent+'/long-memory'
    def headers(self,owner='alice',key='request'):return {'Authorization':'Bearer '+self.users[owner]['token'],'Idempotency-Key':key}
    def test_real_auth_and_private_memory_not_implied_by_admin_role(self):
        self.assertEqual(self.client.get(self.root).status_code,401)
        self.assertEqual(self.client.post(self.root,json={},headers=self.headers('admin')).status_code,403)
        self.assertEqual(self.client.post(self.root,json={},headers=self.headers('bob')).status_code,404)
        response=self.client.post(self.root,json={},headers=self.headers());self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.client.get(self.root,headers=self.headers('bob')).status_code,404)
        self.assertEqual(self.store.query('SELECT * FROM infra_executions'),[])
    def test_http_cas_replay_and_strict_actor_source_fields(self):
        self.client.post(self.root,json={},headers=self.headers())
        path=self.root+'/records/fact';payload={'expected_revision':0,'value':{'fact':'private'}}
        for extra in ({'owner':'bob'},{'source_execution_id':'forged'},{'writer_id':'admin'},{'namespace_id':'other'}):
            self.assertEqual(self.client.put(path,json=payload|extra,headers=self.headers()).status_code,422)
        self.assertEqual(self.client.put(path,json=payload|{'expected_revision':True},headers=self.headers()).status_code,422)
        first=self.client.put(path,json=payload,headers=self.headers());self.assertEqual(first.status_code,200,first.text)
        self.assertNotIn('value',first.json())
        self.assertEqual(self.client.put(path,json=payload,headers=self.headers()).json(),first.json())
        self.assertEqual(self.client.put(path,json=payload,headers=self.headers(key='stale')).status_code,409)
        self.assertEqual(self.client.post(path+'/delete',json={'expected_revision':1},headers=self.headers(key='delete')).status_code,200)
        self.assertEqual(self.client.put(path,json=payload,headers=self.headers()).json(),first.json())
        self.assertEqual(self.client.get(path,headers=self.headers()).json()['state'],'DELETED')
    def test_write_only_cannot_read_and_revoked_write_cannot_replay(self):
        self.client.post(self.root,json={},headers=self.headers())
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='memory:read'")
        path=self.root+'/records/fact';payload={'expected_revision':0,'value':'private'}
        self.assertEqual(self.client.put(path,json=payload,headers=self.headers()).status_code,200)
        self.assertEqual(self.client.get(path,headers=self.headers()).status_code,403)
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='memory:write'")
        self.assertEqual(self.client.put(path,json=payload,headers=self.headers()).status_code,403)
