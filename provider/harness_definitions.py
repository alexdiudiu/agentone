"""Private reusable application definitions; execution Harness contracts remain separate."""
import hashlib
import json
import time
from .agent_domain import AgentDomain,Quota
from .conversations import canonical,identifier
from .db import Conflict
from .drafts import Drafts
from .products import Products,TransactionStore,require
from .publication_policy import validate_policy

SCHEMA='''
CREATE TABLE IF NOT EXISTS harness_definitions(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,description TEXT NOT NULL,
 body_json TEXT NOT NULL,revision INTEGER NOT NULL,state TEXT NOT NULL CHECK(state IN ('ACTIVE','ARCHIVED')),
 created_at REAL NOT NULL,updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS harness_definition_versions(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),definition_id TEXT NOT NULL REFERENCES harness_definitions(id),
 version INTEGER NOT NULL,definition_revision INTEGER NOT NULL,name TEXT NOT NULL,description TEXT NOT NULL,
 body_json TEXT NOT NULL,content_sha256 TEXT NOT NULL,created_at REAL NOT NULL,
 UNIQUE(definition_id,version),UNIQUE(definition_id,definition_revision));
CREATE TABLE IF NOT EXISTS draft_harness_origins(
 draft_id TEXT PRIMARY KEY REFERENCES agent_drafts(id),owner TEXT NOT NULL REFERENCES users(id),
 harness_version_id TEXT NOT NULL REFERENCES harness_definition_versions(id),content_sha256 TEXT NOT NULL,created_at REAL NOT NULL);
CREATE INDEX IF NOT EXISTS harness_definition_owner ON harness_definitions(owner,created_at,id);
'''


def label(value,maximum):
    if type(value) is not str or not value.strip() or len(value)>maximum or '\0' in value:raise ValueError('Invalid application definition name')


def revision(value):
    if type(value) is not int or not 0<=value<2**63-1:raise ValueError('Invalid definition revision')


class HarnessDefinitions:
    def __init__(self,store):self.store=store

    @staticmethod
    def active(con,owner,ref):
        row=AgentDomain.owned(con,'harness_definitions',ref,owner)
        if row['state']!='ACTIVE':raise Conflict('Harness definition is archived')
        return row

    @staticmethod
    def validate(payload):
        if type(payload) is not dict or set(payload)!={'name','description','body'}:raise ValueError('Invalid definition fields')
        label(payload['name'],80)
        if type(payload['description']) is not str or len(payload['description'])>512 or '\0' in payload['description']:raise ValueError('Invalid definition description')
        Drafts.validate(payload['body']);validate_policy(payload['body']['policy']);canonical(payload,45000)

    @staticmethod
    def view(row,*,body=False):
        result={k:row[k] for k in row.keys() if k not in ('owner','body_json')}
        if body:result['body']=json.loads(row['body_json'])
        return result

    @staticmethod
    def content(row):
        return {'name':row['name'],'description':row['description'],'body':json.loads(row['body_json'])}

    @classmethod
    def checked_version(cls,con,owner,ref):
        row=AgentDomain.owned(con,'harness_definition_versions',ref,owner)
        if hashlib.sha256(canonical(cls.content(row),45000).encode()).hexdigest()!=row['content_sha256']:
            raise Conflict('Harness version content integrity failed')
        return row

    def create(self,owner,payload,key):
        self.validate(payload)
        def perform(con):
            AgentDomain.quota(con,'harness_definitions',owner,16)
            now=time.time();ref=identifier('hdef')
            con.execute("INSERT INTO harness_definitions VALUES(?,?,?,?,?,0,'ACTIVE',?,?)",(ref,owner,payload['name'],payload['description'],canonical(payload['body'],45000),now,now))
            return self.view(AgentDomain.owned(con,'harness_definitions',ref,owner),body=True)
        return Products(self.store).mutation(owner,'harness-definition-create',key,payload,'register',perform)

    def listing(self,owner):
        with self.store.tx() as con:
            require(con,owner,'register')
            return [self.view(r) for r in con.execute('SELECT * FROM harness_definitions WHERE owner=? ORDER BY created_at DESC,id LIMIT 100',(owner,))]

    def get(self,owner,ref):
        with self.store.tx() as con:
            require(con,owner,'register')
            return self.view(AgentDomain.owned(con,'harness_definitions',ref,owner),body=True)

    def update(self,owner,ref,expected,payload,key):
        revision(expected);self.validate(payload)
        def perform(con):
            row=self.active(con,owner,ref)
            if row['revision']!=expected:raise Conflict('Harness definition revision changed')
            con.execute('UPDATE harness_definitions SET name=?,description=?,body_json=?,revision=revision+1,updated_at=? WHERE id=?',(payload['name'],payload['description'],canonical(payload['body'],45000),time.time(),ref))
            return self.view(AgentDomain.owned(con,'harness_definitions',ref,owner),body=True)
        return Products(self.store).mutation(owner,'harness-definition-update:'+ref,key,{'expected_revision':expected,**payload},'register',perform)

    def publish(self,owner,ref,expected,key):
        revision(expected)
        def perform(con):
            require(con,owner,'register')
            row=self.active(con,owner,ref)
            if row['revision']!=expected:raise Conflict('Harness definition revision changed')
            self.validate(self.content(row))
            old=con.execute('SELECT id FROM harness_definition_versions WHERE definition_id=? AND definition_revision=?',(ref,expected)).fetchone()
            if old:return self.view(self.checked_version(con,owner,old['id']))
            count=con.execute('SELECT count(*) FROM harness_definition_versions WHERE definition_id=?',(ref,)).fetchone()[0]
            if count>=32:raise Quota('Harness retained version capacity exceeded')
            version=identifier('hversion');digest=hashlib.sha256(canonical(self.content(row),45000).encode()).hexdigest()
            con.execute('INSERT INTO harness_definition_versions VALUES(?,?,?,?,?,?,?,?,?,?)',(version,owner,ref,count+1,expected,row['name'],row['description'],row['body_json'],digest,time.time()))
            return self.view(self.checked_version(con,owner,version))
        return Products(self.store).mutation(owner,'harness-definition-publish:'+ref,key,{'expected_revision':expected},'publish',perform,also_require=('register',))

    def versions(self,owner,ref):
        with self.store.tx() as con:
            require(con,owner,'register');AgentDomain.owned(con,'harness_definitions',ref,owner)
            ids=con.execute('SELECT id FROM harness_definition_versions WHERE definition_id=? ORDER BY version DESC LIMIT 32',(ref,)).fetchall()
            return [self.view(self.checked_version(con,owner,r['id'])) for r in ids]

    def version(self,owner,ref):
        with self.store.tx() as con:
            require(con,owner,'register');return self.view(self.checked_version(con,owner,ref),body=True)

    def instantiate(self,owner,ref,name,key):
        label(name,80)
        def perform(con):
            row=self.checked_version(con,owner,ref)
            self.active(con,owner,row['definition_id'])
            body=json.loads(row['body_json']);body['name']=name
            draft=Drafts(TransactionStore(con,self.store)).create(owner,body,'harness-instance:'+hashlib.sha256(canonical({'version_id':ref,'key':key}).encode()).hexdigest())
            con.execute('INSERT INTO draft_harness_origins VALUES(?,?,?,?,?)',(draft['id'],owner,ref,row['content_sha256'],time.time()))
            return draft|{'harness_origin':{'harness_version_id':ref,'definition_id':row['definition_id'],'version':row['version'],'content_sha256':row['content_sha256']}}
        return Products(self.store).mutation(owner,'harness-version-instantiate:'+ref,key,{'name':name},'register',perform)

    def archive(self,owner,ref,expected,key):
        revision(expected)
        def perform(con):
            row=self.active(con,owner,ref)
            if row['revision']!=expected:raise Conflict('Harness definition revision changed')
            con.execute("UPDATE harness_definitions SET state='ARCHIVED',revision=revision+1,updated_at=? WHERE id=?",(time.time(),ref))
            return self.view(AgentDomain.owned(con,'harness_definitions',ref,owner))
        return Products(self.store).mutation(owner,'harness-definition-archive:'+ref,key,{'expected_revision':expected},'register',perform)
