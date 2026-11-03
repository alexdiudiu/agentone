"""Owner-scoped mutable drafts, immutable materialization, separate debug sessions."""
import base64,hashlib,json,time
from pathlib import Path
from .agent_domain import AgentDomain
from .conversation_protocol import PROTOCOL,text,SYSTEM_BYTES
from .conversations import Conversations,canonical,identifier
from .products import Products,TransactionStore,require
from .db import Conflict

SCHEMA='''
CREATE TABLE IF NOT EXISTS agent_drafts(id TEXT PRIMARY KEY,owner TEXT NOT NULL REFERENCES users(id),name TEXT NOT NULL,mode TEXT NOT NULL,body_json TEXT NOT NULL,revision INTEGER NOT NULL,state TEXT NOT NULL,product_id TEXT REFERENCES agent_products(id),default_publication_id TEXT REFERENCES conversation_publications(id),created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS version_loop(version_id TEXT PRIMARY KEY REFERENCES agent_versions(id),loop TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS draft_releases(publication_id TEXT PRIMARY KEY REFERENCES conversation_publications(id),draft_id TEXT NOT NULL REFERENCES agent_drafts(id),draft_revision INTEGER NOT NULL,purpose TEXT NOT NULL);
'''

class Drafts:
 def __init__(self,store):self.store=store
 @staticmethod
 def validate(body):
  required={'name','mode','source_b64','dependency_profile','input_mode','prompt_mode','system','policy'}
  if type(body) is not dict or set(body)-required-{'harness'} or required-set(body):raise ValueError('Invalid draft fields')
  if 'harness' in body:
   from .harness_contract import compile_manifest
   h=body['harness']
   if type(h) is not dict or set(h)-{'declaration','template_id','managed_templates','browser_policy','skill_version_ids','knowledge_version_ids','memory_namespace_id'} or not {'declaration','template_id'}<=set(h) or type(h['template_id']) is not str or not h['template_id'].startswith('template-') or len(h['template_id'])>80:raise ValueError('Invalid Harness selection')
   if 'skill_version_ids' in h:
    from .skill_bindings import references
    references(h['skill_version_ids'])
   if 'browser_policy' in h:
    from .browser_policy import normalize
    normalize(h['browser_policy'])
   compiled=compile_manifest(h['declaration'])
   if compiled['loop_owner']!=('platform' if body['mode']=='configured' else 'agent') or compiled['manifest']['dependency_profile']!=body['dependency_profile']:raise ValueError('Harness mode or dependencies do not match draft')
  text(body['name'],240)
  if not body['name'].strip() or len(body['name'])>80 or body['mode'] not in ('configured','byo'):raise ValueError('Invalid draft name or mode')
  text(body['system'],SYSTEM_BYTES,empty=True)
  if body['input_mode'] not in ('text','json') or body['prompt_mode'] not in ('external','code') or body['dependency_profile'] not in ('stdlib-v1','langgraph-v1'):raise ValueError('Invalid Agent contract')
  if body['prompt_mode']=='code' and body['system']:raise ValueError('Code-managed prompt cannot have external system')
  if body['mode']=='configured':
   if body['source_b64'] or body['input_mode']!='text' or body['prompt_mode']!='external' or body['dependency_profile']!='stdlib-v1' or not body['policy'].get('model'):raise ValueError('Configured Agent requires standard Loop and model')
  else:
   raw=base64.b64decode(body['source_b64'],validate=True);raw.decode('utf-8')
   if not 0<len(raw)<=30000 or b'\0' in raw:raise ValueError('Invalid draft source')
  canonical(body,45000)
  return body
 @staticmethod
 def view(con,owner,ref):
  d=AgentDomain.owned(con,'agent_drafts',ref,owner);d['body']=json.loads(d.pop('body_json'))
  from .lifecycle import Lifecycle
  d['availability']=Lifecycle.availability_view(con,owner,d['product_id']) if d['product_id'] else None
  origin=con.execute('SELECT o.harness_version_id,o.content_sha256,v.definition_id,v.version FROM draft_harness_origins o JOIN harness_definition_versions v ON v.id=o.harness_version_id WHERE o.draft_id=? AND o.owner=?',(ref,owner)).fetchone()
  d['harness_origin']=dict(origin) if origin else None
  d['releases']=[dict(r) for r in con.execute('SELECT publication_id,draft_revision,purpose FROM draft_releases WHERE draft_id=? ORDER BY rowid DESC',(ref,))]
  return d
 def listing(self,owner):
  with self.store.tx() as con:return [self.view(con,owner,r[0]) for r in con.execute('SELECT id FROM agent_drafts WHERE owner=? ORDER BY created_at DESC',(owner,))]
 def get(self,owner,ref):
  with self.store.tx() as con:return self.view(con,owner,ref)
 def create(self,owner,body,key):
  self.validate(body)
  def action(con):
   AgentDomain.quota(con,'agent_drafts',owner,4,active=True);ref=identifier('draft')
   con.execute("INSERT INTO agent_drafts VALUES(?,?,?,?,?,0,'ACTIVE',NULL,NULL,?)",(ref,owner,body['name'],body['mode'],canonical(body,45000),time.time()))
   return {'id':ref,'revision':0}
  return Products(self.store).mutation(owner,'draft-create',key,body,'register',action)
 def update(self,owner,ref,revision,body,key):
  self.validate(body)
  def action(con):
   draft=AgentDomain.owned(con,'agent_drafts',ref,owner,live=True)
   if type(revision) is not int or draft['revision']!=revision:raise Conflict('Draft revision changed')
   if body['mode']!=draft['mode']:raise ValueError('Draft mode is immutable')
   if 'harness' in json.loads(draft['body_json']) and 'harness' not in body:raise ValueError('Cannot silently remove an explicit Harness binding')
   con.execute('UPDATE agent_drafts SET name=?,body_json=?,revision=revision+1 WHERE id=?',(body['name'],canonical(body,45000),ref))
   return {'id':ref,'revision':revision+1}
  return Products(self.store).mutation(owner,'draft-update:'+ref,key,{'revision':revision,'body':body},'register',action)
 def _materialize(self,con,owner,draft):
  body=json.loads(draft['body_json']);view=TransactionStore(con,self.store);domain=Conversations(view)
  source=Path(__file__).parent.parent.joinpath('examples/standard_loop/agent.py').read_bytes() if body['mode']=='configured' else base64.b64decode(body['source_b64'],validate=True)
  registration={k:body[k] for k in ('name','dependency_profile','input_mode','prompt_mode')}|{'source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest()}
  if not draft['product_id']:
   product=domain.register(owner,registration,'draft:'+draft['id']);product_id=product['id'];version_id=product['version_id']
   con.execute('UPDATE agent_drafts SET product_id=? WHERE id=?',(product_id,draft['id']))
  else:
   product=Products.product(con,owner,draft['product_id']);product_id=product['id'];version_id=product['version_id']
   declaration=con.execute('SELECT input_mode,prompt_mode FROM conversation_versions WHERE version_id=?',(version_id,)).fetchone()
   if product['sha256']!=registration['sha256'] or product['dependency_profile']!=body['dependency_profile'] or tuple(declaration)!=(body['input_mode'],body['prompt_mode']):
    asset=AgentDomain.owned(con,'agent_products',product_id,owner)['asset_id']
    version=AgentDomain(view).version(owner,asset,registration['source_b64'],registration['sha256'],PROTOCOL,body['dependency_profile']);version_id=version['id']
    con.execute('INSERT INTO conversation_versions VALUES(?,?,?)',(version_id,body['input_mode'],body['prompt_mode']))
   con.execute('UPDATE agent_products SET version_id=?,name=? WHERE id=?',(version_id,body['name'],product_id))
  con.execute('INSERT OR IGNORE INTO version_loop VALUES(?,?)',(version_id,'standard' if body['mode']=='configured' else 'byo'))
  return Products.product(con,owner,product_id)
 def prepare(self,owner,ref,revision,key):
  def action(con):
   draft=AgentDomain.owned(con,'agent_drafts',ref,owner,live=True)
   if type(revision) is not int or draft['revision']!=revision:raise Conflict('Draft revision changed')
   return self._materialize(con,owner,draft)
  return Products(self.store).mutation(owner,'draft-prepare:'+ref,key,{'revision':revision},'register',action)
 def default(self,owner,ref,revision,publication,key):
  def action(con):
   draft=AgentDomain.owned(con,'agent_drafts',ref,owner,live=True)
   if type(revision) is not int or draft['revision']!=revision:raise Conflict('Draft revision changed')
   pub=Conversations.publication(con,owner,publication)
   if pub['state']!='ONLINE' or not con.execute("SELECT 1 FROM draft_releases WHERE draft_id=? AND publication_id=? AND purpose='publish'",(ref,publication)).fetchone():raise Conflict('Choose an online published release of this Agent')
   con.execute('UPDATE agent_drafts SET default_publication_id=?,revision=revision+1 WHERE id=?',(publication,ref))
   return {'id':ref,'revision':revision+1,'default_publication_id':publication}
  return Products(self.store).mutation(owner,'draft-default:'+ref,key,{'revision':revision,'publication_id':publication},'publish',action)
 def release(self,owner,ref,revision,purpose,key):
  if purpose not in ('debug','publish'):raise ValueError('Invalid release purpose')
  def action(con):
   require(con,owner,'register');draft=AgentDomain.owned(con,'agent_drafts',ref,owner,live=True)
   if type(revision) is not int or draft['revision']!=revision:raise Conflict('Draft revision changed')
   body=json.loads(draft['body_json']);view=TransactionStore(con,self.store);domain=Conversations(view)
   product=self._materialize(con,owner,draft);product_id=product['id']
   pub=domain.publish(owner,product_id,body['policy'],body['system'],'release:'+key,harness=body.get('harness'))
   con.execute('INSERT INTO draft_releases VALUES(?,?,?,?)',(pub['id'],ref,revision,purpose))
   if purpose=='publish':con.execute('UPDATE agent_drafts SET default_publication_id=? WHERE id=?',(pub['id'],ref))
   result={'publication':pub,'draft_id':ref,'draft_revision':revision,'purpose':purpose}
   if purpose=='debug':result['conversation']=domain.create(owner,pub['id'],'debug:'+key)
   return result
  return Products(self.store).mutation(owner,'draft-release:'+ref,key,{'revision':revision,'purpose':purpose},'publish',action)
