"""Scoped lifecycle controls and retryable cleanup of exclusively owned conversation data."""
import json,time
from pathlib import Path
from .agent_domain import AgentDomain,Missing
from .conversations import Conversations,identifier
from .products import Products,require
from .db import Conflict

SCHEMA='''
CREATE TABLE IF NOT EXISTS lifecycle_audit(seq INTEGER PRIMARY KEY,owner TEXT NOT NULL,resource_id TEXT NOT NULL,action TEXT NOT NULL,created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS conversation_cleanup(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),conversation_id TEXT UNIQUE NOT NULL REFERENCES conversations(id),state TEXT NOT NULL,error TEXT,updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS product_lifecycle(id TEXT PRIMARY KEY REFERENCES agent_products(id),owner TEXT NOT NULL REFERENCES users(id),state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS agent_availability(id TEXT PRIMARY KEY REFERENCES agent_products(id),owner TEXT NOT NULL REFERENCES users(id),state TEXT NOT NULL CHECK(state IN ('ONLINE','OFFLINE')),revision INTEGER NOT NULL);
'''

class Lifecycle:
 def __init__(self,store):self.store=store
 @staticmethod
 def availability_view(con,owner,ref):
  row=con.execute('SELECT state,revision FROM agent_availability WHERE id=? AND owner=?',(ref,owner)).fetchone()
  return dict(row) if row else {'state':'ONLINE','revision':0}
 @staticmethod
 def available(con,ref):
  if con.execute("SELECT 1 FROM agent_availability WHERE id=? AND state='OFFLINE'",(ref,)).fetchone():raise Conflict('Agent is offline')
 def availability(self,owner,ref,online,revision,key):
  if type(online) is not bool or type(revision) is not int or revision<0:raise ValueError('Invalid availability fields')
  def perform(con):
   AgentDomain.owned(con,'agent_products',ref,owner)
   if con.execute('SELECT 1 FROM product_lifecycle WHERE id=?',(ref,)).fetchone() or con.execute("SELECT 1 FROM agent_drafts WHERE product_id=? AND state!='ACTIVE'",(ref,)).fetchone():raise Conflict('Archived or deleted Agent cannot change availability')
   current=self.availability_view(con,owner,ref)
   if revision!=current['revision']:raise Conflict('Agent availability revision changed')
   state='ONLINE' if online else 'OFFLINE'
   con.execute('INSERT INTO agent_availability VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state,revision=excluded.revision',(ref,owner,state,revision+1))
   if not online:con.execute("UPDATE conversation_publications SET state='OFFLINE',revision=revision+1 WHERE product_id=? AND owner=? AND state='ONLINE'",(ref,owner))
   self.audit(con,owner,ref,'AGENT_'+state)
   return {'id':ref,'state':state,'revision':revision+1,'existing_executions':'continue','publications_automatically_enabled':False}
  return Products(self.store).mutation(owner,'agent-availability:'+ref,key,{'online':online,'expected_revision':revision},'publish',perform)
 @staticmethod
 def audit(con,owner,ref,action):con.execute('INSERT INTO lifecycle_audit(owner,resource_id,action,created_at) VALUES(?,?,?,?)',(owner,ref,action,time.time()))
 @staticmethod
 def idle(con,conversation):
  Conversations(None)._reconcile(con,conversation)
  if AgentDomain.busy(con,conversation['workspace_id']):raise Conflict('Conversation has an active execution or lease')
 def publication(self,owner,ref,action,revision,key):
  if action not in ('archive','stop'):raise ValueError('Invalid publication action')
  def perform(con):
   pub=Conversations.publication(con,owner,ref)
   if type(revision) is not int or pub['revision']!=revision:raise Conflict('Publication revision changed')
   convs=[dict(r) for r in con.execute('SELECT * FROM conversations WHERE publication_id=?',(ref,))]
   if action=='archive':
    if pub['state']!='OFFLINE':raise Conflict('Take publication offline before archiving')
    for c in convs:self.idle(con,c)
    con.execute("UPDATE conversation_publications SET state='ARCHIVED',revision=revision+1 WHERE id=?",(ref,))
   else:
    con.execute("UPDATE conversation_publications SET state=CASE WHEN state='ONLINE' THEN 'OFFLINE' ELSE state END,revision=revision+1 WHERE id=?",(ref,))
    for c in convs:
     for turn in con.execute("SELECT execution_id FROM conversation_turns WHERE conversation_id=? AND state='ACTIVE'",(c['id'],)).fetchall():
      self.store.cancel_in_tx(con,turn[0])
   self.audit(con,owner,ref,action.upper());return Conversations.publication(con,owner,ref)
  return Products(self.store).mutation(owner,'publication-'+action+':'+ref,key,{'revision':revision},'publish',perform)
 def draft(self,owner,ref,action,revision,key):
  if action not in ('archive','delete'):raise ValueError('Invalid draft action')
  def perform(con):
   d=AgentDomain.owned(con,'agent_drafts',ref,owner)
   if type(revision) is not int or d['revision']!=revision:raise Conflict('Draft revision changed')
   for r in con.execute('SELECT p.* FROM conversation_publications p JOIN draft_releases r ON r.publication_id=p.id WHERE r.draft_id=?',(ref,)):
    if r['state']=='ONLINE':raise Conflict('Take all releases offline first')
    for c in con.execute('SELECT * FROM conversations WHERE publication_id=?',(r['id'],)).fetchall():self.idle(con,dict(c))
   state='DELETED' if action=='delete' else 'ARCHIVED'
   con.execute('UPDATE agent_drafts SET state=?,revision=revision+1 WHERE id=?',(state,ref))
   if action=='delete':con.execute("UPDATE agent_drafts SET body_json='{}' WHERE id=?",(ref,))
   self.audit(con,owner,ref,action.upper());return {'id':ref,'state':state}
  return Products(self.store).mutation(owner,'draft-'+action+':'+ref,key,{'revision':revision},'register',perform)
 def product(self,owner,ref,action,key):
  if action not in ('archive','delete'):raise ValueError('Invalid Agent action')
  def perform(con):
   AgentDomain.owned(con,'agent_products',ref,owner)
   if con.execute('SELECT 1 FROM agent_drafts WHERE product_id=?',(ref,)).fetchone():raise Conflict('Manage this Agent through its draft')
   for pub in con.execute('SELECT * FROM conversation_publications WHERE product_id=?',(ref,)).fetchall():
    if pub['state']=='ONLINE':raise Conflict('Take all publications offline first')
    for c in con.execute('SELECT * FROM conversations WHERE publication_id=?',(pub['id'],)).fetchall():self.idle(con,dict(c))
   state='DELETED' if action=='delete' else 'ARCHIVED'
   con.execute('INSERT INTO product_lifecycle VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state',(ref,owner,state));self.audit(con,owner,ref,action.upper())
   return {'id':ref,'state':state}
  return Products(self.store).mutation(owner,'product-'+action+':'+ref,key,{},'register',perform)
 def close(self,owner,ref,revision,key):
  def perform(con):
   c=AgentDomain.owned(con,'conversations',ref,owner);self.idle(con,c)
   c=AgentDomain.owned(con,'conversations',ref,owner)
   if type(revision) is not int or c['version']!=revision:raise Conflict('Conversation version changed')
   if c['state']!='ACTIVE':raise Conflict('Conversation is not active')
   con.execute("UPDATE conversations SET state='CLOSED',version=version+1 WHERE id=?",(ref,));self.audit(con,owner,ref,'CLOSE')
   return {'id':ref,'state':'CLOSED'}
  return Products(self.store).mutation(owner,'conversation-close:'+ref,key,{'version':revision},'invoke',perform)
 def cleanup(self,owner,ref,key):
  def perform(con):
   c=AgentDomain.owned(con,'conversations',ref,owner);self.idle(con,c)
   if c['state'] not in ('CLOSED','CLEANING','DELETED'):raise Conflict('Close conversation before cleanup')
   # An explicit extra reference means this is no longer exclusive data.
   if con.execute('SELECT 1 FROM agent_service_revisions WHERE workspace_id=? AND id!=?',(c['workspace_id'],c['revision_id'])).fetchone() or con.execute('SELECT 1 FROM agent_sessions WHERE workspace_id=? AND id!=?',(c['workspace_id'],c['session_id'])).fetchone():raise Conflict('Workspace has shared references')
   if c['memory_id'] and con.execute('SELECT 1 FROM memory_bindings WHERE namespace_id=? AND revision_id!=?',(c['memory_id'],c['revision_id'])).fetchone():raise Conflict('Memory has shared references')
   job=con.execute('SELECT * FROM conversation_cleanup WHERE conversation_id=?',(ref,)).fetchone()
   if job:return dict(job)
   jid=identifier('cleanup');con.execute("INSERT INTO conversation_cleanup VALUES(?,?,?,'PENDING',NULL,?)",(jid,owner,ref,time.time()))
   con.execute("UPDATE conversations SET state='CLEANING',version=version+1 WHERE id=?",(ref,));self.audit(con,owner,ref,'CLEANUP_REQUESTED')
   return {'id':jid,'state':'PENDING','conversation_id':ref}
  job=Products(self.store).mutation(owner,'conversation-cleanup:'+ref,key,{},'workspace_write',perform)
  self.process(job['id'])
  return self.store.query('SELECT id,conversation_id,state,error FROM conversation_cleanup WHERE id=? AND owner=?',(job['id'],owner))[0]
 def process(self,jid):
  # Serial transaction excludes new references/admission while deletion is underway.
  try:
   with self.store.tx() as con:
    job=con.execute('SELECT * FROM conversation_cleanup WHERE id=?',(jid,)).fetchone()
    if not job or job['state']=='DONE':return
    c=AgentDomain.owned(con,'conversations',job['conversation_id'],job['owner']);self.idle(con,c)
    turns=con.execute('SELECT execution_id FROM conversation_turns WHERE conversation_id=?',(c['id'],)).fetchall()
    for turn in turns:
     eid=turn[0];folder=self.store.root/'artifacts'/eid;root=folder.resolve()
     if folder.is_symlink() or root.parent!=(self.store.root/'artifacts').resolve():raise ValueError('Artifact directory denied')
     for artifact in con.execute('SELECT path FROM artifacts WHERE execution_id=?',(eid,)).fetchall():
      p=self.store.root/artifact[0]
      if p.is_symlink() or not p.resolve().is_relative_to(root):raise ValueError('Artifact cleanup path denied')
      p.unlink(missing_ok=True)
     con.execute('DELETE FROM artifacts WHERE execution_id=?',(eid,))
     if root.is_dir():
      # Include unreferenced files left by a pre-commit crash in this exclusive folder.
      for orphan in root.iterdir():
       if orphan.is_symlink() or not orphan.is_file():raise ValueError('Unexpected artifact entry')
       orphan.unlink()
      root.rmdir()
     execution=con.execute('SELECT request_json FROM infra_executions WHERE id=?',(eid,)).fetchone();request=json.loads(execution[0]);request['input']={}
     con.execute('UPDATE infra_executions SET request_json=? WHERE id=?',(json.dumps(request),eid))
     con.execute("UPDATE runtime_jobs SET log='' WHERE execution_id=?",(eid,))
     con.execute("UPDATE capability_calls SET response_json='{}' WHERE execution_id=?",(eid,))
     con.execute("UPDATE managed_tool_calls SET response_json='{}' WHERE execution_id=?",(eid,))
     for call in con.execute('SELECT seq,response_json FROM external_calls WHERE execution_id=?',(eid,)).fetchall():
      response=json.loads(call['response_json'] or '{}');safe={'redacted':True,'usage':response.get('usage',{}),'real_model_call':response.get('real_model_call') is True}
      con.execute('UPDATE external_calls SET response_json=? WHERE execution_id=? AND seq=?',(json.dumps(safe),eid,call['seq']))
     con.execute('DELETE FROM conversation_results WHERE execution_id=?',(eid,))
    con.execute("UPDATE conversation_turns SET input_json='{}',context_json='{}' WHERE conversation_id=?",(c['id'],))
    con.execute('DELETE FROM conversation_messages WHERE conversation_id=?',(c['id'],))
    con.execute("UPDATE workspace_snapshots SET files_json='{}',size=0 WHERE workspace_id=?",(c['workspace_id'],))
    con.execute("UPDATE agent_workspaces SET state='DELETED' WHERE id=?",(c['workspace_id'],))
    con.execute("UPDATE agent_sessions SET state='DELETED' WHERE id=?",(c['session_id'],))
    if c['memory_id']:
     con.execute('DELETE FROM memory_documents WHERE namespace_id=?',(c['memory_id'],));con.execute("UPDATE memory_namespaces SET state='DELETED' WHERE id=?",(c['memory_id'],))
    con.execute("UPDATE memory_bindings SET state='REVOKED' WHERE revision_id=?",(c['revision_id'],));con.execute("UPDATE external_bindings SET state='REVOKED' WHERE revision_id=?",(c['revision_id'],))
    con.execute("UPDATE conversations SET state='DELETED',version=version+1 WHERE id=?",(c['id'],));con.execute("UPDATE conversation_cleanup SET state='DONE',error=NULL,updated_at=? WHERE id=?",(time.time(),jid));self.audit(con,job['owner'],c['id'],'CLEANUP_DONE')
  except Exception:
   with self.store.tx() as con:con.execute("UPDATE conversation_cleanup SET state='FAILED',error='Cleanup failed; retry or contact administrator',updated_at=? WHERE id=?",(time.time(),jid))
 def retry_pending(self):
  for row in self.store.query("SELECT id FROM conversation_cleanup WHERE state='PENDING' LIMIT 2"):self.process(row['id'])
