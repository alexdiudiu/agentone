"""P6 explicit operator test identity. No existing credentials or business state reset."""
import hashlib,json,os,secrets,sqlite3,subprocess
from pathlib import Path
root=Path('/opt/agent-one-lab');private=Path('/etc/agent-one-lab');c=sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3');c.row_factory=sqlite3.Row
assert c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
assert c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
journal=private/'p6-operator.json'
if not journal.exists():
 baseline={}
 for w in c.execute("SELECT id,revision FROM agent_workspaces WHERE state='ACTIVE'"):
  snap=c.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?',(w['id'],w['revision'])).fetchone()[0]
  baseline[w['id']]={'revision':w['revision'],'sha256':hashlib.sha256(snap.encode()).hexdigest()}
 journal.write_text(json.dumps({'baseline':baseline}));journal.chmod(0o600)
backup=root/'backups/p6-users.json.before'
if not backup.exists():backup.write_bytes((private/'users.json').read_bytes());backup.chmod(0o600)
users=json.loads((private/'users.json').read_text())
if 'p6-check' not in users:users['p6-check']={'role':'user','token':secrets.token_urlsafe(40),'grants':['register','publish','invoke','workspace_write','model:deepseek-anthropic-v1']}
(private/'users.json').write_text(json.dumps(users));os.chown(private/'users.json',10001,10001);(private/'users.json').chmod(0o600)
# Seed the isolated operator identity using the deployed Store; no application restart required.
code="import json;from provider.db import Store;Store().seed_users(json.load(open('/run/secrets/users.json')))"
subprocess.run(['docker','exec','agentone-provider-lab-api-1','python','-c',code],check=True)
print(json.dumps({'owner':'p6-check','baseline_workspaces':len(json.loads(journal.read_text())['baseline']),'prior_users_backup':str(backup)}))
