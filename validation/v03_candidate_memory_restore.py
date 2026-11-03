"""Actual private disposable SQLite restore gate; only fixed synthetic content."""
import base64
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
from provider.conversations import Conversations
from provider.db import Store,Conflict
from provider.long_memory import LongMemory
from provider.memory_forget import ForgetLedger


def main():
    root=Path(os.environ['PROVIDER_DATA']);root.mkdir(exist_ok=True)
    ledger=ForgetLedger.initialize(root/'independent-journal');os.environ['PROVIDER_MEMORY_LEDGER']=str(ledger.path)
    store=Store(root/'live');store.init()
    store.seed_users({n:{'role':'user','token':n*40,'grants':['register','publish','memory:read','memory:write']} for n in ['alice','bob']})
    source=b'print(42)';body={'name':'Restore proof','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external'}
    domain=Conversations(store);agents={n:domain.register(n,body,n)['id'] for n in ['alice','bob']};memory=LongMemory(store)
    for n in agents:memory.create(n,agents[n],'create');memory.put(n,agents[n],'fact',{'total':42,'owner':n},0,'put')
    backup=root/'before-delete.sqlite3'
    with sqlite3.connect(store.path) as live,sqlite3.connect(backup) as out:live.backup(out)
    memory.delete('alice',agents['alice'],'fact',1,'delete')
    restored=root/'restore';restored.mkdir();shutil.copy2(backup,restored/'provider.sqlite3');copy=Store(restored);copy.init();copy.init()
    with copy.tx() as con:ledger.reconcile(con)
    reader=LongMemory(copy)
    assert reader.get('alice',agents['alice'],'fact')['state']=='DELETED'
    assert reader.get('bob',agents['bob'],'fact')['value']=={'total':42,'owner':'bob'}
    try:reader.put('alice',agents['alice'],'fact','stale console edit',1,'stale')
    except Conflict:pass
    else:raise AssertionError('Stale write revived memory')
    reader.put('alice',agents['alice'],'fact',{'explicit_new_version':True},2,'recreate');copy.init()
    assert reader.get('alice',agents['alice'],'fact')['value']=={'explicit_new_version':True}
    ns=memory.info('alice',agents['alice'])
    try:
        with store.tx() as con:
            memory.mutate_in_tx(con,ns,'alice','crash','delete',0,'crash')
            raise RuntimeError('crash before main DB commit')
    except RuntimeError:pass
    assert memory.get('alice',agents['alice'],'crash')['state']=='DELETED'
    raw=(ledger.path/'ledger.jsonl').read_bytes();assert b'total' not in raw and b'explicit_new_version' not in raw
    (ledger.path/'ledger.jsonl').write_bytes(raw[:-1])
    try:memory.get('alice',agents['alice'],'fact')
    except Conflict:pass
    else:raise AssertionError('Corrupt journal did not close access')
    (ledger.path/'ledger.jsonl').write_bytes(raw)
    with store.tx() as con:proof=ledger.reconcile(con)
    report={'passed':True,'old_snapshot_deleted_value_blocked':True,'other_owner_preserved':True,'explicit_recreation_preserved':True,'stale_console_write_denied':True,'intent_survives_db_rollback':True,'corrupt_journal_denied':True,'metadata_only_ledger':True,'repeat_replay':True,'ledger_entries':proof['ledger_seq'],'model_calls':0,'backend_calls':0,'production_data_modified':False}
    (root/'memory-restore-result.json').write_text(json.dumps(report));print(json.dumps(report))


if __name__=='__main__':main()
