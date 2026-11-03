import json
import unittest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from provider.db import Conflict
from provider.memory_governance import MemoryGovernance
from provider.long_memory_api import make_router
from provider.products import Denied
from tests import test_long_memory_calls as call_fixtures
from tests import test_long_memory as memory_fixtures
from tests import test_harness_bff as bff_fixtures


class GovernanceCore(unittest.TestCase):
    def setUp(self):
        self.fixture=call_fixtures.LongMemoryCallsTests();self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown);self.addCleanup(self.fixture.doCleanups)
        self.f=self.fixture;self.g=MemoryGovernance(self.f.store)
    def source(self,key='fact'):return self.g.provenance('alice',self.f.product['id'],key)
    def preview(self,key='fact'):return self.g.forget_preview('alice',self.f.product['id'],key)
    def test_owner_and_missing_origins_contain_no_value(self):
        missing=self.source();self.assertEqual(missing['record']['state'],'MISSING');self.assertEqual(missing['origin']['kind'],'none')
        self.f.memory.put('alice',self.f.product['id'],'fact','private-body',0,'owner')
        source=self.source();self.assertEqual(source['origin'],{'kind':'owner','verified':True,'actor_id':'alice'})
        self.assertNotIn('private-body',json.dumps(source));self.assertEqual(source['coverage'],'current_revision_only')
    def test_failed_execution_origin_uses_live_execution_state_without_reconciling_turn(self):
        self.f.ready();self.f.put();self.f.store.transition(self.f.execution['id'],'FAILED','private-error-do-not-expose')
        source=self.source();self.assertEqual(source['origin']['execution_state'],'FAILED')
        self.assertTrue(source['origin']['written_by_failed_or_canceled_execution'])
        self.assertFalse(source['origin']['success_result_committed'])
        self.assertNotIn('private-error-do-not-expose',json.dumps(source));self.assertNotIn('private-fact',json.dumps(source))
        self.assertEqual(self.f.store.query('SELECT state FROM conversation_turns WHERE execution_id=?',(self.f.execution['id'],))[0]['state'],'ACTIVE')
    def test_cleaned_source_still_has_verifiable_minimal_origin(self):
        from provider.lifecycle import Lifecycle
        self.f.ready();self.f.put();self.f.store.transition(self.f.execution['id'],'FAILED','failed');self.f.store.set_lease(self.f.lease['id'],'RELEASED')
        version=self.f.domain.get('alice',self.f.conv['id'])['version'];life=Lifecycle(self.f.store)
        life.close('alice',self.f.conv['id'],version,'close');life.cleanup('alice',self.f.conv['id'],'cleanup')
        source=self.source();self.assertTrue(source['origin']['verified']);self.assertEqual(source['origin']['conversation_state'],'DELETED')
        self.assertEqual(self.f.memory.get('alice',self.f.product['id'],'fact')['value'],'private-fact')
    def test_unverified_foreign_markers_do_not_leave_source_endpoint(self):
        self.f.ready();self.f.put()
        with self.f.store.tx() as con:
            con.execute("UPDATE long_memory_records SET source_conversation_id='conv-other-owner-private' WHERE key='fact'")
        source=self.source();self.assertEqual(source['origin'],{'kind':'unverified','verified':False})
        self.assertNotIn('conv-other-owner-private',json.dumps(source))
        self.assertNotIn(self.f.execution['id'],json.dumps(source))
    def test_preview_counts_unreleased_terminal_lease_and_excludes_unbound_history(self):
        self.f.ready();self.f.put();self.assertEqual(self.preview()['active_bound_executions'],1)
        self.f.store.transition(self.f.execution['id'],'FAILED','failed')
        self.assertEqual(self.preview()['active_bound_executions'],1)
        self.f.store.set_lease(self.f.lease['id'],'RELEASED');self.assertEqual(self.preview()['active_bound_executions'],0)
        preview=self.preview();self.assertFalse(preview['global_erasure_supported']);self.assertFalse(preview['stops_active_executions'])
        self.assertFalse(preview['restore_reconciliation_implemented']);self.assertTrue(preview['restore_reconciliation_required'])
        self.assertEqual(len(preview['copy_categories']),4)
    def test_preview_is_read_only_and_stale_revision_cannot_delete_new_value(self):
        self.f.memory.put('alice',self.f.product['id'],'fact','private-body',0,'first')
        with self.f.store.tx() as con:
            tables=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
            before={t:[tuple(r) for r in con.execute('SELECT * FROM '+t)] for t in tables}
        preview=self.preview();self.source();self.assertNotIn('private-body',json.dumps(preview))
        with self.f.store.tx() as con:after={t:[tuple(r) for r in con.execute('SELECT * FROM '+t)] for t in tables}
        self.assertEqual(before,after)
        self.f.memory.put('alice',self.f.product['id'],'fact','new-value',1,'newer')
        with self.assertRaises(Conflict):self.f.memory.delete('alice',self.f.product['id'],'fact',preview['required_expected_revision'],'stale-delete')
        self.assertEqual(self.f.memory.get('alice',self.f.product['id'],'fact')['value'],'new-value')
    def test_deleted_preview_retains_no_old_value_and_read_permission_is_independent(self):
        self.f.memory.put('alice',self.f.product['id'],'fact','private-body',0,'first');self.f.memory.delete('alice',self.f.product['id'],'fact',1,'delete')
        self.assertEqual(self.preview()['required_expected_revision'],2);self.assertEqual(self.preview()['delete_effect'],'write_or_advance_tombstone_only')
        self.assertNotIn('private-body',json.dumps(self.preview()))
        with self.f.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='memory:read'")
        with self.assertRaises(Denied):self.preview()
        with self.assertRaises(Denied):self.source()


class GovernanceHTTP(unittest.TestCase):
    headers=memory_fixtures.LongMemoryHTTP.headers
    def setUp(self):
        memory_fixtures.LongMemoryHTTP.setUp(self)
    def test_real_bearer_authority_and_no_private_source_payload(self):
        self.client.post(self.root,json={},headers=self.headers())
        self.client.put(self.root+'/records/fact',json={'expected_revision':0,'value':'private-value'},headers=self.headers())
        for suffix in ('provenance','forget-preview'):
            path=self.root+'/records/fact/'+suffix
            self.assertEqual(self.client.get(path).status_code,401)
            self.assertEqual(self.client.get(path,headers=self.headers('bob')).status_code,404)
            self.assertEqual(self.client.get(path,headers=self.headers('admin')).status_code,403)
            response=self.client.get(path,headers=self.headers());self.assertEqual(response.status_code,200,response.text)
            self.assertNotIn('private-value',response.text)


class GovernanceBFF(unittest.TestCase):
    def setUp(self):
        bff_fixtures.HarnessBFFTests.setUp(self);self.addCleanup(lambda:bff_fixtures.HarnessBFFTests.tearDown(self))
        from provider.long_memory_api import make_router
        from provider.conversations import Conversations
        from provider.long_memory import LongMemory
        self.upstream.app.include_router(make_router(self.store,self.api.user))
        for name in ('developer','reviewer'):self.records[name]['grants']+=['memory:read','memory:write']
        self.store.seed_users(self.records)
        source=b'print(1)'
        import hashlib,base64
        self.agent=Conversations(self.store).register('developer',{'name':'Private Memory','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external'},'memory-agent')['id']
        memory=LongMemory(self.store);memory.create('developer',self.agent,'namespace')
        memory.put('developer',self.agent,'fact','private-value',0,'put')
        memory.put('developer',self.agent,'a..b',42,0,'dot-key')
        self.root='/console/v2/api/long-memory/'+self.agent
    def test_console_owner_isolation_read_only_and_no_admin_bypass(self):
        client=self.clients['developer']
        for suffix in ('','/records','/records/fact','/records/fact/provenance','/records/fact/forget-preview'):
            result=client.get(self.root+suffix);self.assertEqual(result.status_code,200,result.text)
            self.assertEqual(self.clients['reviewer'].get(self.root+suffix).status_code,404)
        self.assertEqual(client.post(self.root+'/records/fact/forget-preview',json={},headers=self.headers['developer']).status_code,405)
        self.assertEqual(client.get('/console/v2/api/requests').json(),[])
        self.assertEqual(self.store.query('SELECT * FROM infra_executions'),[])
        raw=client.get(self.root+'/records/fact/provenance').text
        self.assertNotIn('private-value',raw)
        for record in self.records.values():self.assertNotIn(record['token'],raw)
    def test_strict_owner_client_paths_and_scoped_dot_keys(self):
        self.assertEqual(self.clients['developer'].get(self.root+'/records/a..b/provenance').status_code,200)
        from console.v2_client import OwnerClient
        from console.accounts import Principal
        principal=Principal('developer','developer','developer','developer')
        client=OwnerClient(self.tmp.name+'/users.json',lambda *args:{})
        with self.assertRaises(ValueError):client.call(principal,'/agentone/v3/agents/'+self.agent+'/long-memory/records/fact','POST',{})
        with self.assertRaises(ValueError):client.call(principal,'/agentone/v3/agents/'+self.agent+'/long-memory/records/../fact')
        with self.assertRaises(ValueError):client.call(principal,'/agentone/v3/agents/'+self.agent+'/long-memory/records/fact?owner=reviewer')
