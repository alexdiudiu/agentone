"""Private immutable text versions and bounded lexical retrieval with citations."""
import hashlib
import os
import re
import time
from .agent_domain import AgentDomain, Quota, packed
from .conversations import identifier
from .conversation_protocol import text
from .db import Conflict
from .memory_forget import ForgetLedger, LedgerUnavailable
from .products import Products, require

SCHEMA='''
CREATE TABLE IF NOT EXISTS knowledge_documents(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),title TEXT NOT NULL,revision INTEGER NOT NULL,
 state TEXT NOT NULL CHECK(state IN ('ACTIVE','DELETED')),created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS knowledge_versions(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),document_id TEXT NOT NULL REFERENCES knowledge_documents(id),
 version INTEGER NOT NULL,title TEXT NOT NULL,body TEXT,content_sha256 TEXT NOT NULL,created_at REAL NOT NULL,
 UNIQUE(document_id,version));
CREATE INDEX IF NOT EXISTS knowledge_owner ON knowledge_documents(owner,created_at,id);
'''


def ledger():
    path=os.environ.get('PROVIDER_KNOWLEDGE_LEDGER')
    if not path:raise LedgerUnavailable('Independent knowledge deletion ledger required')
    return ForgetLedger(path)


def reconcile(con):
    rows,_=ledger().read()
    for event in rows:
        if event['key']!='document' or event['agent_id']!='knowledge:'+event['namespace_id']:
            raise LedgerUnavailable('Invalid knowledge deletion ledger scope')
        ref=event['namespace_id'];owner=event['owner']
        con.execute("UPDATE knowledge_documents SET state='DELETED' WHERE id=? AND owner=?",(ref,owner))
        con.execute('UPDATE knowledge_versions SET body=NULL WHERE document_id=? AND owner=?',(ref,owner))


def validate(payload):
    if type(payload) is not dict or set(payload)!={'title','text'}:raise ValueError('Invalid knowledge fields')
    text(payload['title'],240);text(payload['text'],16000)
    if len(payload['title'])>80:raise ValueError('Knowledge title exceeds 80 characters')
    packed(payload,17000)


def digest(title,body):return hashlib.sha256(packed({'title':title,'text':body},17000).encode()).hexdigest()


class Knowledge:
    def __init__(self,store):self.store=store

    @staticmethod
    def version(con,owner,ref):
        reconcile(con)
        row=AgentDomain.owned(con,'knowledge_versions',ref,owner)
        doc=AgentDomain.owned(con,'knowledge_documents',row['document_id'],owner)
        if doc['state']!='ACTIVE' or row['body'] is None:raise Conflict('Knowledge document deleted')
        if digest(row['title'],row['body'])!=row['content_sha256']:raise Conflict('Knowledge version integrity failed')
        return row

    @staticmethod
    def summary(row):return {k:row[k] for k in row.keys() if k not in ('owner','body')}

    def create(self,owner,payload,key):
        validate(payload)
        def action(con):
            reconcile(con);AgentDomain.quota(con,'knowledge_documents',owner,16)
            ref=identifier('knowledge');now=time.time()
            con.execute("INSERT INTO knowledge_documents VALUES(?,?,?,0,'ACTIVE',?)",(ref,owner,payload['title'],now))
            vid=identifier('kversion')
            con.execute('INSERT INTO knowledge_versions VALUES(?,?,?,?,?,?,?,?)',(vid,owner,ref,1,payload['title'],payload['text'],digest(payload['title'],payload['text']),now))
            return {'id':ref,'revision':0,'version_id':vid,'content_sha256':digest(payload['title'],payload['text'])}
        return Products(self.store).mutation(owner,'knowledge-create',key,payload,'register',action,also_require=('publish',))

    def update(self,owner,ref,expected,payload,key):
        validate(payload)
        if type(expected) is not int or not 0<=expected<2**63-1:raise ValueError('Invalid knowledge revision')
        def action(con):
            reconcile(con);doc=AgentDomain.owned(con,'knowledge_documents',ref,owner)
            if doc['state']!='ACTIVE' or doc['revision']!=expected:raise Conflict('Knowledge state or revision changed')
            if expected>=31:raise Quota('Knowledge retained version quota exceeded')
            vid=identifier('kversion')
            con.execute('INSERT INTO knowledge_versions VALUES(?,?,?,?,?,?,?,?)',(vid,owner,ref,expected+2,payload['title'],payload['text'],digest(payload['title'],payload['text']),time.time()))
            con.execute('UPDATE knowledge_documents SET revision=revision+1,title=? WHERE id=?',(payload['title'],ref))
            return {'id':ref,'revision':expected+1,'version_id':vid,'content_sha256':digest(payload['title'],payload['text'])}
        return Products(self.store).mutation(owner,'knowledge-update:'+ref,key,{'expected_revision':expected,**payload},'register',action,also_require=('publish',))

    def listing(self,owner):
        with self.store.tx() as con:
            require(con,owner,'register');reconcile(con)
            return [self.summary(r) for r in con.execute('SELECT * FROM knowledge_documents WHERE owner=? ORDER BY created_at DESC,id LIMIT 16',(owner,))]

    def get(self,owner,ref):
        with self.store.tx() as con:
            require(con,owner,'register');reconcile(con)
            doc=AgentDomain.owned(con,'knowledge_documents',ref,owner)
            versions=[self.summary(r) for r in con.execute('SELECT * FROM knowledge_versions WHERE document_id=? AND owner=? ORDER BY version DESC',(ref,owner))]
            return self.summary(doc)|{'versions':versions}

    def read(self,owner,ref):
        with self.store.tx() as con:
            require(con,owner,'register');row=self.version(con,owner,ref)
            return self.summary(row)|{'text':row['body']}

    def delete(self,owner,ref,expected,key):
        if type(expected) is not int or not 0<=expected<2**63-1:raise ValueError('Invalid knowledge revision')
        def action(con):
            reconcile(con);doc=AgentDomain.owned(con,'knowledge_documents',ref,owner)
            if doc['revision']!=expected:raise Conflict('Knowledge revision changed')
            if doc['state']=='ACTIVE':
                ledger().append({'namespace_id':ref,'owner':owner,'agent_id':'knowledge:'+ref,'key':'document','revision':expected+1})
            reconcile(con)
            # Receipts contain identifiers only, never document contents.
            return {'id':ref,'state':'DELETED','revision':expected}
        return Products(self.store).mutation(owner,'knowledge-delete:'+ref,key,{'expected_revision':expected},'register',action)

    @classmethod
    def freeze(cls,con,owner,ids):
        if type(ids) is not list or len(ids)>4 or any(type(i) is not str for i in ids) or len(set(ids))!=len(ids):raise ValueError('Select at most four distinct knowledge versions')
        return [cls.summary(cls.version(con,owner,ref)) for ref in ids]

    @classmethod
    def search(cls,con,owner,refs,query):
        text(query,256)
        tokens=set(re.findall(r'[a-z0-9]+',query.casefold()))
        chinese=''.join(re.findall(r'[\u3400-\u9fff]',query))
        tokens.update(chinese[i:i+2] for i in range(len(chinese)-1))
        if len(chinese)==1:tokens.add(chinese)
        hits=[]
        for ref in refs:
            row=cls.version(con,owner,ref['id'])
            if row['content_sha256']!=ref['content_sha256']:raise Conflict('Pinned knowledge version changed')
            paragraphs=[p for p in row['body'].split('\n\n') if p.strip()]
            for index,paragraph in enumerate(paragraphs):
                score=sum(token in paragraph.casefold() for token in tokens)
                if score:
                    excerpt=paragraph.encode()[:400].decode('utf-8',errors='ignore')
                    hits.append((score,{'document_id':row['document_id'],'version_id':row['id'],'version':row['version'],'title':row['title'].encode()[:120].decode('utf-8',errors='ignore'),
                                       'paragraph':index+1,'content_sha256':row['content_sha256'],'excerpt':excerpt,'truncated':excerpt!=paragraph}))
        hits.sort(key=lambda h:(-h[0],h[1]['version_id'],h[1]['paragraph']))
        result={'matches':[item for _,item in hits[:2]],'retrieval':'lexical-v1'}
        packed(result,2048)
        return result
