"""Two explicit phases on the server: prepare metadata+policy; attach after upgrade.
Uses root-only journal, exact source matching, and never prints credentials.
"""
import base64,hashlib,json,os,sqlite3,sys,time,urllib.request
from pathlib import Path
os.umask(0o077)
ROOT=Path('/opt/agent-one-lab');C=Path('/etc/agent-one-lab/console.json');J=Path('/etc/agent-one-lab/p5a11-operator.json');POL=Path('/etc/agent-one-lab/container-trust/catalog.json')
users=json.loads(Path('/etc/agent-one-lab/users.json').read_text());console=json.loads(C.read_text());journal=json.loads(J.read_text()) if J.exists() else {}
def save():J.write_text(json.dumps(journal,ensure_ascii=False));os.chmod(J,0o600)
def api(uid,path,body=None):
 req=urllib.request.Request('http://127.0.0.1:18100/agentone/v1'+path,headers={'Authorization':'Bearer '+users[uid]['token'],'Content-Type':'application/json'},data=json.dumps(body).encode() if body is not None else None)
 with urllib.request.urlopen(req,timeout=15) as r:return json.load(r)
def lookup(table,where,args):
 with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
  con.row_factory=sqlite3.Row;rows=con.execute('SELECT * FROM '+table+' WHERE '+where,args).fetchall()
 if len(rows)>1:raise RuntimeError('Ambiguous existing operator resource; inspect before continuing')
 return dict(rows[0]) if rows else None
def once(key,table,where,args,uid,path,body):
 if key in journal:return journal[key]
 row=lookup(table,where,args)
 if row is None:
  journal['intent']=key;save()
  row=api(uid,path,body)
 journal[key]=row['id'];journal.pop('intent',None);save();return row['id']
def policy(entries):
 POL.parent.mkdir(exist_ok=True);os.chown(POL.parent,0,10001);os.chmod(POL.parent,0o750)
 tmp=POL.with_suffix('.tmp');tmp.write_text(json.dumps({'version':1,'approvals':entries}));os.chown(tmp,0,10001);os.chmod(tmp,0o440);tmp.replace(POL)
phase=sys.argv[1]
if phase=='prepare':
 if journal.get('prepared'):print('Already prepared; retained policy and resource journal.');raise SystemExit
 if 'backup' not in journal:
  stamp=time.strftime('%Y%m%d-%H%M%S');p=ROOT/'backups'/('provider-pre-p5a11-'+stamp+'.sqlite3')
  with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as src,sqlite3.connect(p) as dst:src.backup(dst)
  os.chmod(p,0o600);journal['backup']=str(p);save()
 preset=api('user-a','/versions/'+console['version_id']);source=(ROOT/'examples/console-agent/agent.py').read_bytes()
 assert hashlib.sha256(source).hexdigest()==preset['sha256']==console['source_sha']
 grant={k:preset[k] for k in ('dependency_profile','dependency_sha256')}
 journal['preset_approval']={'approval_id':'p5a11-runtime-guide-reviewed','owner':'user-a','version_id':preset['id'],'source_sha256':preset['sha256'],**grant}
 fixture=(ROOT/'examples/container-trust-agent/agent.py').read_bytes();sha=hashlib.sha256(fixture).hexdigest();assets=api('user-b','/assets');assert assets
 version=once('test_version','agent_versions','owner=? AND sha256=?',('user-b',sha),'user-b','/assets/'+assets[0]['id']+'/versions',{'source_b64':base64.b64encode(fixture).decode(),'sha256':sha,'dependency_profile':'stdlib-v1'})
 ws=once('test_workspace','agent_workspaces','owner=? AND name=?',('user-b','P5A1.1 trusted-container acceptance'),'user-b','/workspaces',{'name':'P5A1.1 trusted-container acceptance'})
 mem=once('test_memory','memory_namespaces','owner=? AND name=?',('user-b','P5A1.1 trusted-container acceptance'),'user-b','/memory-namespaces',{'name':'P5A1.1 trusted-container acceptance'})
 journal['test_approval']={'approval_id':'p5a11-bounded-fixture-reviewed','owner':'user-b','version_id':version,'source_sha256':sha,'dependency_profile':'stdlib-v1','dependency_sha256':None}
 policy([journal['preset_approval'],journal['test_approval']]);journal['prepared']=True;save();print('Prepared private backup, exact-version approvals and bounded test fixture; no Container revisions yet.')
elif phase=='attach':
 assert journal.get('prepared')
 if journal.get('attached'):print('Already attached; no new service revisions.');raise SystemExit
 def revision(key,uid,version,workspace,seconds,bindings):
  body={'version_id':version,'workspace_id':workspace,'runtime_kind':'container','required_isolation':'any','timeout_seconds':seconds,**bindings}
  if key in journal:return journal[key]
  with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
   rows=con.execute("SELECT id FROM agent_service_revisions WHERE owner=? AND version_id=? AND workspace_id=? AND json_extract(config_json,'$.runtime_kind')='container' AND json_extract(config_json,'$.timeout_seconds')=?",(uid,version,workspace,seconds)).fetchall()
  if len(rows)>1:raise RuntimeError('Ambiguous existing revision')
  if rows:journal[key]=rows[0][0]
  else:journal['intent']=key;save();journal[key]=api(uid,'/service-revisions',body)['id']
  journal.pop('intent',None);save();return journal[key]
 binding={'memory_binding':{'namespace_id':journal['test_memory'],'operations':['get','put']}}
 revision('test_revision','user-b',journal['test_version'],journal['test_workspace'],30,binding)
 revision('test_timeout_revision','user-b',journal['test_version'],journal['test_workspace'],1,binding)
 live=revision('console_container_revision','user-a',console['version_id'],console['workspace_id'],90,{'memory_binding':{'namespace_id':console['memory_id'],'operations':['get','put']},'mcp_binding':{'server_id':'runtime-docs-v1','tools':['runtime_info']},'model_binding':{'connection_id':'deepseek-anthropic-v1'}})
 # Same private access code, same Session/Workspace/Memory; only add runtime reference.
 console['revisions']['container']=live;tmp=C.with_suffix('.tmp');tmp.write_text(json.dumps(console));os.chown(tmp,0,10001);os.chmod(tmp,0o440);tmp.replace(C)
 journal['attached']=True;save();print('Attached exactly one production Container revision and two bounded fixture revisions; existing identity and state retained.')
else:raise SystemExit('Expected prepare or attach')
