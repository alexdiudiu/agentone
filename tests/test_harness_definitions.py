import concurrent.futures
import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from fastapi import FastAPI
from fastapi.testclient import TestClient
from provider.harness_definitions import HarnessDefinitions
from provider.drafts import Drafts
from provider.db import Conflict
from provider.agent_domain import Missing
from provider.products import Denied
from tests import test_drafts as fixtures


class Definitions(unittest.TestCase):
    setUp=fixtures.DraftTests.setUp
    tearDown=fixtures.DraftTests.tearDown
    body=fixtures.DraftTests.body
    def payload(self):return {'name':'Reusable application','description':'Private application definition','body':self.body()}
    def create(self):return HarnessDefinitions(self.store).create('alice',self.payload(),'definition')
    def version(self):
        self.definition=self.create()
        return HarnessDefinitions(self.store).publish('alice',self.definition['id'],0,'version')
    def test_versions_and_created_agents_do_not_follow_mutable_definition(self):
        domain=HarnessDefinitions(self.store);version=self.version();ref=self.definition['id']
        a=domain.instantiate('alice',version['id'],'Agent A','a');b=domain.instantiate('alice',version['id'],'Agent B','b')
        self.assertNotEqual(a['id'],b['id']);drafts=Drafts(self.store)
        self.assertEqual(drafts.get('alice',a['id'])['harness_origin']['harness_version_id'],version['id'])
        payload=self.payload();payload['body']['system']='New instructions'
        domain.update('alice',ref,0,payload,'update');new=domain.publish('alice',ref,1,'second-version')
        self.assertEqual(new['version'],2)
        self.assertEqual(domain.version('alice',version['id'])['body']['system'],'First instruction')
        self.assertEqual(drafts.get('alice',a['id'])['body']['system'],'First instruction')
        edited=drafts.get('alice',a['id'])['body'];edited['system']='Agent-local change'
        drafts.update('alice',a['id'],0,edited,'local-edit')
        self.assertEqual(drafts.get('alice',a['id'])['harness_origin']['harness_version_id'],version['id'])
        self.assertEqual(self.store.query('SELECT * FROM infra_executions'),[])
        self.assertEqual(self.store.query('SELECT * FROM long_memory_namespaces'),[])
    def test_same_revision_has_one_version_even_concurrent_new_keys(self):
        ref=self.create()['id'];domain=HarnessDefinitions(self.store)
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda k:domain.publish('alice',ref,0,k),['a','b']))
        self.assertEqual(results[0],results[1]);self.assertEqual(len(domain.versions('alice',ref)),1)
    def test_cas_and_changed_idempotency_body_fail_without_modification(self):
        domain=HarnessDefinitions(self.store);original=self.create();payload=self.payload();payload['body']['system']='new'
        domain.update('alice',original['id'],0,payload,'change')
        with self.assertRaises(Conflict):domain.update('alice',original['id'],0,self.payload(),'stale')
        with self.assertRaises(Conflict):domain.create('alice',payload,'definition')
        self.assertEqual(domain.get('alice',original['id'])['revision'],1)
    def test_other_owner_and_platform_admin_cannot_read_or_instantiate(self):
        domain=HarnessDefinitions(self.store);v=self.version()
        with self.assertRaises(Missing):domain.version('bob',v['id'])
        with self.assertRaises(Missing):domain.instantiate('bob',v['id'],'foreign','foreign')
        self.store.seed_users({'admin':{'role':'admin','token':'a'*40,'grants':['platform:manage']}})
        with self.assertRaises(Denied):domain.listing('admin')
        self.assertNotIn('source_b64',json.dumps(domain.listing('alice')))
        self.assertNotIn('First instruction',json.dumps(domain.versions('alice',self.definition['id'])))
    def test_revoked_permissions_apply_before_replay(self):
        domain=HarnessDefinitions(self.store);v=self.version();ref=self.definition['id']
        domain.instantiate('alice',v['id'],'Agent A','a')
        with self.store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner='alice' AND permission='register'")
        with self.assertRaises(Denied):domain.instantiate('alice',v['id'],'Agent A','a')
        with self.assertRaises(Denied):domain.publish('alice',ref,0,'version')
    def test_archive_retains_existing_instances_and_versions_but_blocks_new(self):
        domain=HarnessDefinitions(self.store);v=self.version();ref=self.definition['id'];a=domain.instantiate('alice',v['id'],'Agent A','a')
        domain.archive('alice',ref,0,'archive')
        with self.assertRaises(Conflict):domain.instantiate('alice',v['id'],'Agent B','b')
        with self.assertRaises(Conflict):domain.publish('alice',ref,1,'new')
        self.assertEqual(Drafts(self.store).get('alice',a['id'])['state'],'ACTIVE')
        self.assertEqual(domain.version('alice',v['id'])['version'],1)
    def test_corrupt_version_cannot_be_read_or_instantiated(self):
        domain=HarnessDefinitions(self.store);v=self.version()
        with self.store.tx() as con:con.execute("UPDATE harness_definition_versions SET description='tampered' WHERE id=?",(v['id'],))
        with self.assertRaises(Conflict):domain.version('alice',v['id'])
        with self.assertRaises(Conflict):domain.instantiate('alice',v['id'],'Agent A','a')
        self.assertEqual(self.store.query('SELECT * FROM draft_harness_origins'),[])
    def test_long_request_keys_and_same_key_for_different_versions_are_safe(self):
        domain=HarnessDefinitions(self.store);v=self.version();key='x'*128
        one=domain.instantiate('alice',v['id'],'Agent A',key)
        self.assertEqual(one,domain.instantiate('alice',v['id'],'Agent A',key))
        domain.update('alice',self.definition['id'],0,self.payload(),'update');v2=domain.publish('alice',self.definition['id'],1,'v2')
        self.assertNotEqual(one['id'],domain.instantiate('alice',v2['id'],'Agent B',key)['id'])
    def test_instantiate_rolls_back_draft_when_origin_cannot_commit(self):
        domain=HarnessDefinitions(self.store);v=self.version()
        with self.store.tx() as con:con.execute("CREATE TRIGGER reject_origin BEFORE INSERT ON draft_harness_origins BEGIN SELECT RAISE(ABORT,'injected'); END")
        with self.assertRaises(Exception):domain.instantiate('alice',v['id'],'Agent A','a')
        self.assertEqual(Drafts(self.store).listing('alice'),[])
    def test_unknown_fields_or_invalid_policy_are_rejected(self):
        domain=HarnessDefinitions(self.store)
        for payload in [self.payload()|{'owner':'bob'},self.payload()|{'body':self.body()|{'namespace_id':'foreign'}},self.payload()|{'body':self.body()|{'policy':self.policy|{'timeout_seconds':True}}}]:
            with self.assertRaises(ValueError):domain.create('alice',payload,'invalid')
    def test_schema18_upgrade_preserves_all_old_rows(self):
        with self.store.tx() as con:
            for t in ('draft_harness_origins','harness_definition_versions','harness_definitions'):con.execute('DROP TABLE '+t)
            con.execute('DELETE FROM schema_version WHERE version=19')
            tables=[r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
            old={t:[tuple(r) for r in con.execute('SELECT * FROM '+t)] for t in tables}
        self.store.init();self.store.init()
        with self.store.tx() as con:self.assertEqual(old,{t:[tuple(r) for r in con.execute('SELECT * FROM '+t)] for t in tables})

    def test_changed_capability_catalog_requires_explicit_new_definition_version(self):
        from tests.test_harness_bindings import HarnessBindingTests
        from provider.harness_contract import CAPABILITIES,CatalogChanged
        f=HarnessBindingTests();f.setUp();self.addCleanup(f.tearDown)
        body={'name':'Bound template','mode':'byo','source_b64':f.registration['source_b64'],'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'','policy':f.policy,'harness':f.selection()}
        domain=HarnessDefinitions(f.store);definition=domain.create('alice',{'name':'Bound application','description':'','body':body},'create')
        version=domain.publish('alice',definition['id'],0,'publish')
        with patch.dict(CAPABILITIES,{'workspace':CAPABILITIES['workspace']|{'scope':'changed-fixture'}}):
            self.assertEqual(domain.version('alice',version['id'])['body'],body)
            with self.assertRaises(CatalogChanged):domain.instantiate('alice',version['id'],'New Agent','new')
        self.assertEqual(f.store.query('SELECT * FROM draft_harness_origins'),[])


class DefinitionsHTTP(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.DraftTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        with patch.dict(os.environ,{'PROVIDER_DATA':self.f.tmp.name}):api=importlib.import_module('provider.api')
        p=patch.object(api,'store',self.f.store);p.start();self.addCleanup(p.stop)
        from provider.harness_definitions_api import make_router
        app=FastAPI();app.include_router(make_router(self.f.store,api.user));self.client=TestClient(app);self.addCleanup(self.client.close)
        self.root='/agentone/v4/harness-definitions';self.headers={'Authorization':'Bearer '+self.f.users['alice']['token'],'Idempotency-Key':'create'}
        self.payload={'name':'HTTP Harness','description':'private','body':self.f.body()}
    def test_real_auth_strict_fields_and_immutable_instantiation(self):
        self.assertEqual(self.client.get(self.root).status_code,401)
        self.assertEqual(self.client.post(self.root,json=self.payload|{'owner':'bob'},headers=self.headers).status_code,422)
        created=self.client.post(self.root,json=self.payload,headers=self.headers);self.assertEqual(created.status_code,201,created.text);ref=created.json()['id']
        bob={'Authorization':'Bearer '+self.f.users['bob']['token']}
        self.assertEqual(self.client.get(self.root+'/'+ref,headers=bob).status_code,404)
        version=self.client.post(self.root+'/'+ref+'/versions',json={'expected_revision':0},headers=self.headers|{'Idempotency-Key':'publish'})
        self.assertEqual(version.status_code,201,version.text);vid=version.json()['id']
        created=self.client.post(self.root+'/versions/'+vid+'/instances',json={'name':'New Agent'},headers=self.headers|{'Idempotency-Key':'instantiate'})
        self.assertEqual(created.status_code,201,created.text)
        self.assertEqual(Drafts(self.f.store).get('alice',created.json()['id'])['harness_origin']['harness_version_id'],vid)
        self.assertEqual(self.f.store.query('SELECT * FROM infra_executions'),[])
    def test_bool_revision_and_foreign_scope_fields_rejected(self):
        ref=self.client.post(self.root,json=self.payload,headers=self.headers).json()['id']
        for body in ({'expected_revision':True},{'expected_revision':0,'namespace_id':'foreign'}):
            self.assertEqual(self.client.post(self.root+'/'+ref+'/versions',json=body,headers=self.headers).status_code,422)
