"""Run only on server as root. No credentials leave this process or private config."""
import base64,hashlib,json,os,secrets,sqlite3,time,urllib.request
from pathlib import Path
os.umask(0o077)
root=Path('/opt/agent-one-lab'); config=Path('/etc/agent-one-lab/console.json')
if config.exists():
 print('Existing console config retained; no new resources created.');raise SystemExit
users=json.loads(Path('/etc/agent-one-lab/users.json').read_text())
def api(path,body=None):
 req=urllib.request.Request('http://127.0.0.1:18100/agentone/v1'+path,headers={'Authorization':'Bearer '+users['user-a']['token'],'Content-Type':'application/json'},data=json.dumps(body).encode() if body is not None else None)
 with urllib.request.urlopen(req,timeout=20) as r:return json.load(r)
# Online private backup, before creating any preset resource. Find actual DB from known data mount.
paths=list(Path('/var/lib/agent-one-lab').glob('provider.sqlite3'))
if len(paths)!=1:raise RuntimeError('Expected exactly one provider database: check data mount before seed')
backup=root/'backups'/('provider-pre-p5a1-'+time.strftime('%Y%m%d-%H%M%S')+'.sqlite3');backup.parent.mkdir(exist_ok=True)
with sqlite3.connect(paths[0]) as source,sqlite3.connect(backup) as destination:source.backup(destination)
os.chmod(backup,0o600)
assets=api('/assets');assert assets
source=(root/'examples/console-agent/agent.py').read_bytes();sha=hashlib.sha256(source).hexdigest()
version=api('/assets/'+assets[0]['id']+'/versions',{'source_b64':base64.b64encode(source).decode(),'sha256':sha,'dependency_profile':'langgraph-v1'})
workspace=api('/workspaces',{'name':'P5A1 · 网页体验 Workspace'})
memory=api('/memory-namespaces',{'name':'P5A1 · 网页体验 Memory'})
session=api('/sessions',{'name':'P5A1 · 网页体验 Session','workspace_id':workspace['id']})
revisions={}
for kind in ('vm','microvm'):
 r=api('/service-revisions',{'version_id':version['id'],'workspace_id':workspace['id'],'runtime_kind':kind,'required_isolation':'dedicated_kernel','timeout_seconds':90,'memory_binding':{'namespace_id':memory['id'],'operations':['get','put']},'mcp_binding':{'server_id':'runtime-docs-v1','tools':['runtime_info']},'model_binding':{'connection_id':'deepseek-anthropic-v1'}})
 revisions[kind]=r['id']
code=secrets.token_urlsafe(15);salt=secrets.token_bytes(16)
c={'version_id':version['id'],'source_sha':sha,'workspace_id':workspace['id'],'memory_id':memory['id'],'session_id':session['id'],'revisions':revisions,'salt':salt.hex(),'code_hash':hashlib.pbkdf2_hmac('sha256',code.encode(),salt,200000).hex()}
config.write_text(json.dumps(c));os.chown(config,0,10001);os.chmod(config,0o440)
codefile=Path('/etc/agent-one-lab/console-access-code');codefile.write_text(code+'\n');os.chmod(codefile,0o600)
print(json.dumps({'seeded':True,'source_sha':sha,'version_id':version['id'],'workspace_id':workspace['id'],'memory_id':memory['id'],'session_id':session['id'],'revisions':revisions,'private_backup':str(backup)},ensure_ascii=False))
