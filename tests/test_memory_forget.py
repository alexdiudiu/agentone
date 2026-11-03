"""Real SQLite snapshots and fsynced external journal; no guest or model."""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from provider.db import Conflict,Store
from provider.long_memory import LongMemory
from provider.memory_forget import ForgetLedger
from tests import test_long_memory as fixtures


class ForgetTests(unittest.TestCase):
    def setUp(self):
        self.fixture=fixtures.LongMemoryCore();self.fixture.setUp();self.addCleanup(self.fixture.doCleanups)
        self.f=self.fixture;self.memory=self.f.memory;self.agent=self.f.agent;self.f.create()
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.ledger=ForgetLedger.initialize(Path(self.tmp.name)/'ledger')
        p=patch.dict(os.environ,{'PROVIDER_MEMORY_LEDGER':str(self.ledger.path)});p.start();self.addCleanup(p.stop)
    def snapshot(self):
        path=Path(self.tmp.name)/'backup.sqlite3'
        with sqlite3.connect(self.f.store.path) as live,sqlite3.connect(path) as out:live.backup(out)
        return path
    def restored(self,backup):
        folder=Path(self.tmp.name)/'restored';folder.mkdir(exist_ok=True)
        for suffix in ('','-wal','-shm'):(folder/('provider.sqlite3'+suffix)).unlink(missing_ok=True)
        shutil.copy2(backup,folder/'provider.sqlite3');store=Store(folder);store.init()
        return store,LongMemory(store)
    def put(self,value='private-value',revision=0,key='first'):
        return self.memory.put('alice',self.agent,'fact',value,revision,key)
    def delete(self,revision=1,key='delete'):return self.memory.delete('alice',self.agent,'fact',revision,key)
    def test_deleted_value_cannot_return_from_old_snapshot_and_repeated_restore(self):
        self.put();backup=self.snapshot();self.delete()
        store,memory=self.restored(backup);record=memory.get('alice',self.agent,'fact')
        self.assertEqual(record['revision'],2);self.assertEqual(record['state'],'DELETED');self.assertNotIn('value',record)
        from provider.memory_governance import MemoryGovernance
        self.assertEqual(MemoryGovernance(store).provenance('alice',self.agent,'fact')['origin']['kind'],'restored_deletion')
        store.init();self.assertEqual(memory.get('alice',self.agent,'fact'),record)
        text=(self.ledger.path/'ledger.jsonl').read_text();self.assertNotIn('private-value',text)
        with self.assertRaises(Conflict):memory.put('alice',self.agent,'fact','old-console-pending',1,'pending')
    def test_restored_snapshot_before_namespace_creation_gets_tombstone(self):
        with self.f.store.tx() as con:con.execute('DELETE FROM long_memory_namespaces')
        backup=self.snapshot();self.f.create();self.put();self.delete()
        _,memory=self.restored(backup)
        self.assertEqual(memory.get('alice',self.agent,'fact')['state'],'DELETED')
    def test_explicit_recreation_and_other_owners_are_preserved(self):
        self.put();self.f.memory.create('bob',self.f.bob,'create')
        self.f.memory.put('bob',self.f.bob,'fact','bob-value',0,'bob')
        self.delete();self.put('new-value',2,'recreate');backup=self.snapshot()
        _,memory=self.restored(backup)
        self.assertEqual(memory.get('alice',self.agent,'fact')['value'],'new-value')
        self.assertEqual(memory.get('bob',self.f.bob,'fact')['value'],'bob-value')
    def test_intent_durable_even_if_main_database_transaction_rolls_back(self):
        self.put()
        with self.f.store.tx() as con:ns=dict(con.execute('SELECT * FROM long_memory_namespaces').fetchone())
        with self.assertRaises(RuntimeError):
            with self.f.store.tx() as con:
                self.memory.mutate_in_tx(con,ns,'alice','fact','delete',1,'delete')
                raise RuntimeError('simulated crash before DB commit')
        current=self.memory.get('alice',self.agent,'fact')
        self.assertEqual(current['state'],'DELETED');self.assertEqual(current['revision'],2)
        self.assertNotIn('value',current)
    def test_stale_cas_does_not_add_deletion_intent(self):
        self.put()
        with self.assertRaises(Conflict):self.delete(0)
        self.assertEqual(self.ledger.read()[1]['seq'],0)
        self.assertEqual(self.memory.get('alice',self.agent,'fact')['value'],'private-value')
    def test_old_put_receipt_does_not_resurrect_value_after_restore(self):
        self.put();backup=self.snapshot();self.delete();_,memory=self.restored(backup)
        self.assertEqual(memory.put('alice',self.agent,'fact','private-value',0,'first')['applied_revision'],1)
        self.assertEqual(memory.get('alice',self.agent,'fact')['state'],'DELETED')
    def test_missing_partial_or_corrupt_ledger_fail_closed(self):
        self.put();self.delete();path=self.ledger.path/'ledger.jsonl';raw=path.read_bytes()
        for bad in (raw[:-1],raw.replace(b'"revision":2',b'"revision":9')):
            path.write_bytes(bad)
            with self.assertRaises(Conflict):self.memory.get('alice',self.agent,'fact')
        path.write_bytes(raw);path.unlink()
        self.f.store.init()
        with self.assertRaises(Conflict):self.memory.get('alice',self.agent,'fact')
    def test_fsynced_append_with_old_head_is_recovered_but_head_ahead_rejected(self):
        self.put();head=self.ledger.path/'head.json';old=head.read_bytes();self.delete();head.write_bytes(old)
        self.assertEqual(self.ledger.read()[1]['seq'],1)
        head.write_text(json.dumps({'seq':2,'hash':'0'*64}))
        with self.assertRaises(Conflict):self.ledger.read()

    def test_guest_cached_get_and_put_cannot_recover_deleted_value(self):
        from tests import test_long_memory_calls as calls
        f=calls.LongMemoryCallsTests();f.setUp();self.addCleanup(f.tearDown);self.addCleanup(f.doCleanups)
        f.ready();first=f.put();self.assertTrue(f.call(2)['record']['found'])
        f.memory.delete('alice',f.product['id'],'fact',1,'delete')
        self.assertEqual(f.call(2)['error'],'MEMORY_CHANGED');self.assertEqual(f.put(),first)
        self.assertEqual(f.memory.get('alice',f.product['id'],'fact')['state'],'DELETED')

    def test_adopt_preexisting_deletions_then_restore_earlier_backup(self):
        self.put();backup=self.snapshot()
        with patch.dict(os.environ,{'PROVIDER_MEMORY_LEDGER':''}):self.delete()
        with self.f.store.tx() as con:self.assertEqual(self.ledger.seed_existing_deletions(con),1)
        with self.f.store.tx() as con:self.assertEqual(self.ledger.seed_existing_deletions(con),0)
        _,memory=self.restored(backup)
        self.assertEqual(memory.get('alice',self.agent,'fact')['state'],'DELETED')

    def test_http_ledger_failure_is_unavailable_not_definite_cas_failure(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from provider.long_memory_api import make_router
        app=FastAPI();app.include_router(make_router(self.f.store,lambda:{'id':'alice'}))
        (self.ledger.path/'head.json').unlink()
        with TestClient(app) as client:
            response=client.post('/agentone/v3/agents/'+self.agent+'/long-memory/actions',json={'action':'delete','record_key':'fact','expected_revision':0},headers={'Idempotency-Key':'failure'})
        self.assertEqual(response.status_code,503)
