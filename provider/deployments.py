"""Private fixed endpoints; generation changes never retarget existing conversations."""
import hashlib
import time
from .agent_domain import AgentDomain,Missing,Quota
from .conversations import Conversations,canonical,identifier
from .db import Conflict
from .harness_definitions import label,revision
from .lifecycle import Lifecycle
from .products import Products,TransactionStore,require

SCHEMA='''
CREATE TABLE IF NOT EXISTS deployments(
 id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,
 product_id TEXT NOT NULL REFERENCES agent_products(id),generation INTEGER NOT NULL,
 revision INTEGER NOT NULL,state TEXT NOT NULL CHECK(state IN ('ENABLED','DISABLED')),created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS deployment_generations(
 deployment_id TEXT NOT NULL REFERENCES deployments(id),generation INTEGER NOT NULL,owner TEXT NOT NULL REFERENCES users(id),
 publication_id TEXT NOT NULL REFERENCES conversation_publications(id),content_sha256 TEXT NOT NULL,created_at REAL NOT NULL,
 PRIMARY KEY(deployment_id,generation));
CREATE TABLE IF NOT EXISTS deployment_conversations(
 conversation_id TEXT PRIMARY KEY REFERENCES conversations(id),owner TEXT NOT NULL REFERENCES users(id),
 deployment_id TEXT NOT NULL,generation INTEGER NOT NULL,created_at REAL NOT NULL,
 FOREIGN KEY(deployment_id,generation) REFERENCES deployment_generations(deployment_id,generation));
CREATE INDEX IF NOT EXISTS deployment_owner ON deployments(owner,created_at,id);
'''


def digest(pub):
    content={k:pub[k] for k in ('id','product_id','version_id','snapshot','policy')}
    content['harness_sha256']=pub.get('harness',{}).get('binding_sha256')
    return hashlib.sha256(canonical(content,45000).encode()).hexdigest()


def scoped(kind,ref,key,generation=None):
    return kind+':'+hashlib.sha256(canonical({'deployment':ref,'generation':generation,'key':key}).encode()).hexdigest()


class Deployments:
    def __init__(self,store):self.store=store
    @staticmethod
    def target(con,owner,ref):
        pub=Conversations.publication(con,owner,ref)
        if pub['state']!='ONLINE':raise Conflict('Deployment publication is offline')
        if pub.get('release') and pub['release']['purpose']!='publish':raise Conflict('Debug publications cannot be deployed')
        Lifecycle.available(con,pub['product_id'])
        if con.execute('SELECT 1 FROM product_lifecycle WHERE id=?',(pub['product_id'],)).fetchone() or con.execute("SELECT 1 FROM agent_drafts WHERE product_id=? AND state!='ACTIVE'",(pub['product_id'],)).fetchone():
            raise Conflict('Deployment Agent is archived or deleted')
        from .harness_bindings import check_publication
        check_publication(con,owner,pub)
        return pub
    @staticmethod
    def generation(con,owner,deployment,number):
        row=con.execute('SELECT * FROM deployment_generations WHERE deployment_id=? AND generation=? AND owner=?',(deployment['id'],number,owner)).fetchone()
        if row is None:raise Missing('Deployment generation not found')
        pub=Conversations.publication(con,owner,row['publication_id'])
        if pub['product_id']!=deployment['product_id'] or digest(pub)!=row['content_sha256']:
            raise Conflict('Deployment target integrity failed')
        return dict(row),pub
    @classmethod
    def view(cls,con,owner,ref):
        d=AgentDomain.owned(con,'deployments',ref,owner)
        g,pub=cls.generation(con,owner,d,d['generation'])
        return {k:d[k] for k in ('id','name','product_id','generation','revision','state','created_at')}|{'publication_id':g['publication_id'],'version_id':pub['version_id'],'content_sha256':g['content_sha256'],'endpoint_path':'/agentone/v4/endpoints/'+ref}
    def create(self,owner,name,publication_id,key):
        label(name,80)
        def action(con):
            pub=self.target(con,owner,publication_id);AgentDomain.quota(con,'deployments',owner,16)
            ref=identifier('deploy');now=time.time()
            con.execute("INSERT INTO deployments VALUES(?,?,?,?,1,0,'ENABLED',?)",(ref,owner,name,pub['product_id'],now))
            con.execute('INSERT INTO deployment_generations VALUES(?,1,?,?,?,?)',(ref,owner,publication_id,digest(pub),now))
            return self.view(con,owner,ref)
        return Products(self.store).mutation(owner,'deployment-create',key,{'name':name,'publication_id':publication_id},'publish',action)
    def listing(self,owner):
        with self.store.tx() as con:
            require(con,owner,'publish')
            return [self.view(con,owner,r[0]) for r in con.execute('SELECT id FROM deployments WHERE owner=? ORDER BY created_at DESC,id LIMIT 16',(owner,)).fetchall()]
    def get(self,owner,ref):
        with self.store.tx() as con:
            require(con,owner,'publish');return self.view(con,owner,ref)
    def history(self,owner,ref):
        with self.store.tx() as con:
            require(con,owner,'publish');d=AgentDomain.owned(con,'deployments',ref,owner)
            return [{k:v for k,v in self.generation(con,owner,d,r[0])[0].items() if k!='owner'} for r in con.execute('SELECT generation FROM deployment_generations WHERE deployment_id=? ORDER BY generation DESC LIMIT 32',(ref,)).fetchall()]
    def switch(self,owner,ref,expected,publication_id,key):
        revision(expected)
        def action(con):
            d=AgentDomain.owned(con,'deployments',ref,owner)
            if d['revision']!=expected:raise Conflict('Deployment revision changed')
            self.generation(con,owner,d,d['generation'])
            pub=self.target(con,owner,publication_id)
            if pub['product_id']!=d['product_id']:raise Conflict('Deployment Agent cannot change')
            if con.execute('SELECT publication_id FROM deployment_generations WHERE deployment_id=? AND generation=?',(ref,d['generation'])).fetchone()[0]==publication_id:raise Conflict('Publication is already selected')
            if d['generation']>=32:raise Quota('Deployment generation quota exceeded')
            number=d['generation']+1
            con.execute('INSERT INTO deployment_generations VALUES(?,?,?,?,?,?)',(ref,number,owner,publication_id,digest(pub),time.time()))
            con.execute('UPDATE deployments SET generation=?,revision=revision+1 WHERE id=?',(number,ref))
            return self.view(con,owner,ref)
        return Products(self.store).mutation(owner,'deployment-target:'+ref,key,{'expected_revision':expected,'publication_id':publication_id},'publish',action)
    def status(self,owner,ref,expected,enabled,key):
        revision(expected)
        if type(enabled) is not bool:raise ValueError('Invalid deployment status')
        def action(con):
            d=AgentDomain.owned(con,'deployments',ref,owner)
            if d['revision']!=expected:raise Conflict('Deployment revision changed')
            _,pub=self.generation(con,owner,d,d['generation'])
            if enabled:self.target(con,owner,pub['id'])
            con.execute('UPDATE deployments SET state=?,revision=revision+1 WHERE id=?',('ENABLED' if enabled else 'DISABLED',ref))
            return self.view(con,owner,ref)
        return Products(self.store).mutation(owner,'deployment-status:'+ref,key,{'expected_revision':expected,'enabled':enabled},'publish',action)
    @staticmethod
    def enabled(con,owner,ref):
        d=AgentDomain.owned(con,'deployments',ref,owner)
        if d['state']!='ENABLED':raise Conflict('Endpoint is disabled')
        return d
    def create_conversation(self,owner,ref,key):
        def action(con):
            d=self.enabled(con,owner,ref);_,pub=self.generation(con,owner,d,d['generation']);self.target(con,owner,pub['id'])
            conversation=Conversations(TransactionStore(con,self.store)).create(owner,pub['id'],scoped('endpoint-create',ref,key,d['generation']))
            con.execute('INSERT INTO deployment_conversations VALUES(?,?,?,?,?)',(conversation['id'],owner,ref,d['generation'],time.time()))
            return {'conversation_id':conversation['id'],'deployment_id':ref,'generation':d['generation'],'publication_id':pub['id'],'version':0,'workspace_revision':0}
        return Products(self.store).mutation(owner,'endpoint-create:'+ref,key,{},'invoke',action)
    def associated(self,con,owner,ref,conversation_id):
        d=AgentDomain.owned(con,'deployments',ref,owner)
        mapping=con.execute('SELECT * FROM deployment_conversations WHERE conversation_id=? AND deployment_id=? AND owner=?',(conversation_id,ref,owner)).fetchone()
        if mapping is None:raise Missing('Endpoint conversation not found')
        g,pub=self.generation(con,owner,d,mapping['generation'])
        conversation=AgentDomain.owned(con,'conversations',conversation_id,owner)
        if conversation['publication_id']!=pub['id']:raise Conflict('Endpoint conversation target changed')
        return d,g,pub,conversation
    def conversation(self,owner,ref,conversation_id,*,after_seq=0):
        with self.store.tx() as con:
            require(con,owner,'invoke');_,g,_,c=self.associated(con,owner,ref,conversation_id)
            result=Conversations(TransactionStore(con,self.store)).get(owner,conversation_id,after_seq=after_seq)
            workspace=AgentDomain.owned(con,'agent_workspaces',c['workspace_id'],owner)
            return result|{'deployment_id':ref,'generation':g['generation'],'workspace_revision':workspace['revision']}
    def submit(self,owner,ref,conversation_id,payload,key):
        def action(con):
            self.enabled(con,owner,ref);_,g,pub,_=self.associated(con,owner,ref,conversation_id);self.target(con,owner,pub['id'])
            turn=Conversations(TransactionStore(con,self.store)).submit(owner,conversation_id,payload,scoped('endpoint-turn',ref,key))
            return turn|{'deployment_id':ref,'generation':g['generation'],'publication_id':pub['id']}
        return Products(self.store).mutation(owner,'endpoint-turn:'+ref+':'+conversation_id,key,payload,'invoke',action)
