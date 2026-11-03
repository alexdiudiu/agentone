"""Explicit owner/Agent-scoped long-term KV. Not enabled for guest execution yet."""
import hashlib
import json
import re
import time
import uuid

from .agent_domain import AgentDomain, Missing, Quota, packed
from .db import Conflict
from .products import require

SCHEMA = '''
CREATE TABLE IF NOT EXISTS long_memory_namespaces(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),
 agent_id TEXT NOT NULL REFERENCES agent_products(id),created_at REAL NOT NULL,
 UNIQUE(owner,agent_id));
CREATE TABLE IF NOT EXISTS long_memory_records(
 namespace_id TEXT NOT NULL REFERENCES long_memory_namespaces(id),key TEXT NOT NULL,
 value_json TEXT,revision INTEGER NOT NULL CHECK(revision>0),
 state TEXT NOT NULL CHECK(state IN ('ACTIVE','DELETED')),
 writer_kind TEXT NOT NULL,writer_id TEXT NOT NULL,
 source_conversation_id TEXT,source_execution_id TEXT,
 created_at REAL NOT NULL,updated_at REAL NOT NULL,
 CHECK((state='ACTIVE' AND value_json IS NOT NULL) OR (state='DELETED' AND value_json IS NULL)),
 PRIMARY KEY(namespace_id,key));
CREATE TABLE IF NOT EXISTS long_memory_receipts(
 namespace_id TEXT NOT NULL REFERENCES long_memory_namespaces(id),idem_key TEXT NOT NULL,
 request_hash TEXT NOT NULL,response_json TEXT NOT NULL,created_at REAL NOT NULL,
 PRIMARY KEY(namespace_id,idem_key));
CREATE TABLE IF NOT EXISTS long_memory_audit(
 seq INTEGER PRIMARY KEY,namespace_id TEXT NOT NULL REFERENCES long_memory_namespaces(id),
 key TEXT NOT NULL,operation TEXT NOT NULL,revision INTEGER NOT NULL,
 writer_kind TEXT NOT NULL,writer_id TEXT NOT NULL,created_at REAL NOT NULL);
'''


def valid_key(value):
    if type(value) is not str or not re.fullmatch(r'[A-Za-z0-9_.-]{1,64}',value):
        raise ValueError('Invalid long-term Memory key')
    return value


def revision(value):
    if type(value) is not int or not 0<=value<2**63-1:
        raise ValueError('Invalid expected Memory revision')
    return value


class LongMemory:
    def __init__(self,store):self.store=store

    @staticmethod
    def agent(con,owner,agent_id,*,writable=False):
        AgentDomain.owned(con,'agent_products',agent_id,owner)
        if writable and (con.execute("SELECT 1 FROM product_lifecycle WHERE id=? AND state='DELETED'",(agent_id,)).fetchone() or
                         con.execute("SELECT 1 FROM agent_drafts WHERE product_id=? AND state='DELETED'",(agent_id,)).fetchone()):
            raise Conflict('Deleted Agent cannot create or write long-term Memory')

    @classmethod
    def namespace(cls,con,owner,agent_id,permission):
        require(con,owner,permission);cls.agent(con,owner,agent_id)
        from .memory_forget import reconcile
        reconcile(con,owner,agent_id)
        row=con.execute('SELECT * FROM long_memory_namespaces WHERE owner=? AND agent_id=?',(owner,agent_id)).fetchone()
        if row is None:raise Missing('Long-term Memory namespace not found')
        return dict(row)

    @staticmethod
    def usage(con,namespace):
        row=con.execute("SELECT count(*),coalesce(sum(state='ACTIVE'),0),coalesce(sum(length(CAST(value_json AS BLOB))),0) FROM long_memory_records WHERE namespace_id=?",(namespace,)).fetchone()
        return {'keys_including_deleted':row[0],'active_records':row[1],'bytes':row[2]}

    def create(self,owner,agent_id,idem_key):
        self.idempotency_key(idem_key)
        with self.store.tx() as con:
            require(con,owner,'register');require(con,owner,'memory:write');self.agent(con,owner,agent_id,writable=True)
            from .memory_forget import reconcile
            reconcile(con,owner,agent_id)
            row=con.execute('SELECT * FROM long_memory_namespaces WHERE owner=? AND agent_id=?',(owner,agent_id)).fetchone()
            if row is None:
                ref='longmem-'+uuid.uuid4().hex
                con.execute('INSERT INTO long_memory_namespaces VALUES(?,?,?,?)',(ref,owner,agent_id,time.time()))
                row=con.execute('SELECT * FROM long_memory_namespaces WHERE id=?',(ref,)).fetchone()
            # Creation is set-if-absent at the stable Agent scope, independent of key retries.
            return dict(row)

    def info(self,owner,agent_id):
        with self.store.tx() as con:
            ns=self.namespace(con,owner,agent_id,'memory:read')
            return ns|{'scope':'owner_agent',**self.usage(con,ns['id'])}

    @staticmethod
    def record(row,key):
        if row is None:return {'key':key,'revision':0,'state':'MISSING','found':False}
        result={k:row[k] for k in ('key','revision','state','writer_kind','writer_id','source_conversation_id','source_execution_id','created_at','updated_at')}
        result['found']=row['state']=='ACTIVE'
        if result['found']:result['value']=json.loads(row['value_json'])
        return result

    def get(self,owner,agent_id,key):
        valid_key(key)
        with self.store.tx() as con:
            ns=self.namespace(con,owner,agent_id,'memory:read')
            return self.record(con.execute('SELECT * FROM long_memory_records WHERE namespace_id=? AND key=?',(ns['id'],key)).fetchone(),key)

    def listing(self,owner,agent_id,*,after='',limit=32,include_deleted=False):
        if after:valid_key(after)
        if type(after) is not str or type(limit) is not int or not 1<=limit<=100 or type(include_deleted) is not bool:
            raise ValueError('Invalid Memory cursor')
        with self.store.tx() as con:
            ns=self.namespace(con,owner,agent_id,'memory:read')
            rows=con.execute("SELECT * FROM long_memory_records WHERE namespace_id=? AND key>? AND (? OR state='ACTIVE') ORDER BY key LIMIT ?",(ns['id'],after,include_deleted,limit+1)).fetchall()
            return {'records':[self.record(row,row['key']) for row in rows[:limit]],'next_after':rows[limit-1]['key'] if len(rows)>limit else None}

    @staticmethod
    def idempotency_key(key):
        if type(key) is not str or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',key):raise ValueError('Invalid idempotency key')

    def put(self,owner,agent_id,key,value,expected_revision,idem_key):
        return self.mutate(owner,agent_id,key,'put',expected_revision,idem_key,value)

    def delete(self,owner,agent_id,key,expected_revision,idem_key):
        return self.mutate(owner,agent_id,key,'delete',expected_revision,idem_key)

    def mutate(self,owner,agent_id,key,operation,expected_revision,idem_key,value=None):
        valid_key(key);revision(expected_revision);self.idempotency_key(idem_key)
        if operation not in ('put','delete'):raise ValueError('Invalid long-term Memory operation')
        raw=packed(value,1024) if operation=='put' else None
        request={'key':key,'operation':operation,'expected_revision':expected_revision}
        if operation=='put':request['value']=value
        digest=hashlib.sha256(packed(request,2048).encode()).hexdigest()
        with self.store.tx() as con:
            ns=self.namespace(con,owner,agent_id,'memory:write')
            if operation=='put':self.agent(con,owner,agent_id,writable=True)
            return self.mutate_in_tx(con,ns,owner,key,operation,expected_revision,idem_key,value)

    def mutate_in_tx(self,con,ns,owner,key,operation,expected_revision,idem_key,value=None,*,source=None):
        from .memory_forget import ForgetLedger
        ledger=ForgetLedger.configured()
        namespace=con.execute('SELECT * FROM long_memory_namespaces WHERE id=? AND owner=?',(ns['id'],owner)).fetchone()
        if not namespace:raise Missing('Long-term Memory namespace not found')
        if ledger:ledger.reconcile(con,owner,namespace['agent_id'])
        raw=packed(value,1024) if operation=='put' else None
        request={'key':key,'operation':operation,'expected_revision':expected_revision}
        if operation=='put':request['value']=value
        digest=hashlib.sha256(packed(request,2048).encode()).hexdigest()
        writer_kind='execution' if source else 'owner'
        writer_id=source['execution_id'] if source else owner
        conversation_id=source['conversation_id'] if source else None
        execution_id=source['execution_id'] if source else None
        old_receipt=con.execute('SELECT * FROM long_memory_receipts WHERE namespace_id=? AND idem_key=?',(ns['id'],idem_key)).fetchone()
        if old_receipt:
            if old_receipt['request_hash']!=digest:raise Conflict('Memory idempotency key reused with different content')
            return json.loads(old_receipt['response_json'])
        old=con.execute('SELECT * FROM long_memory_records WHERE namespace_id=? AND key=?',(ns['id'],key)).fetchone()
        if (old['revision'] if old else 0)!=expected_revision:raise Conflict('Memory revision changed')
        usage=self.usage(con,ns['id'])
        if old is None and usage['keys_including_deleted']>=256:raise Quota('Long-term Memory key capacity exceeded')
        if operation=='put':
            active_before=old is not None and old['state']=='ACTIVE'
            previous_bytes=len(old['value_json'].encode()) if active_before else 0
            if usage['active_records']+(not active_before)>32 or usage['bytes']-previous_bytes+len(raw.encode())>32768:
                raise Quota('Long-term Memory data capacity exceeded')
        now=time.time();new_revision=expected_revision+1;state='ACTIVE' if operation=='put' else 'DELETED'
        if operation=='delete' and ledger:
            ledger.append({'namespace_id':ns['id'],'owner':owner,'agent_id':namespace['agent_id'],'key':key,'revision':new_revision})
        con.execute('''INSERT INTO long_memory_records VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(namespace_id,key) DO UPDATE SET value_json=excluded.value_json,revision=excluded.revision,
            state=excluded.state,writer_kind=excluded.writer_kind,writer_id=excluded.writer_id,
            source_conversation_id=excluded.source_conversation_id,source_execution_id=excluded.source_execution_id,updated_at=excluded.updated_at''',
            (ns['id'],key,raw,new_revision,state,writer_kind,writer_id,conversation_id,execution_id,now,now))
        receipt={'operation':operation,'key':key,'applied_revision':new_revision}
        con.execute('INSERT INTO long_memory_receipts VALUES(?,?,?,?,?)',(ns['id'],idem_key,digest,packed(receipt),now))
        con.execute('INSERT INTO long_memory_audit(namespace_id,key,operation,revision,writer_kind,writer_id,created_at) VALUES(?,?,?,?,?,?,?)',
                    (ns['id'],key,operation,new_revision,writer_kind,writer_id,now))
        return receipt
