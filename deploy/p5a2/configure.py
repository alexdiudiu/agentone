"""Run as root on the lab server after reviewing idle state. No secret output."""
import datetime, hashlib, json, os, secrets, sqlite3
from pathlib import Path
base=Path('/etc/agent-one-lab');root=Path('/opt/agent-one-lab')
con=sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3')
assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
backup=root/'backups'/'provider-pre-p5a2.sqlite3'
if not backup.exists():
 target=sqlite3.connect(backup);con.backup(target);target.close();backup.chmod(0o600)
 assert sqlite3.connect(backup).execute('PRAGMA quick_check').fetchone()[0]=='ok'
for name in ['users.json','console.json']:
 destination=root/'backups'/('p5a2-'+name+'.before')
 if not destination.exists():destination.write_bytes((base/name).read_bytes());destination.chmod(0o600)
users=json.loads((base/'users.json').read_text())
if 'lab-builder' not in users:users['lab-builder']={'role':'user','token':secrets.token_urlsafe(40),'grants':['register','publish','invoke','model:deepseek-anthropic-v1']}
else:assert users['lab-builder']['grants']==['register','publish','invoke','model:deepseek-anthropic-v1']
# Keep mount's existing inode for users; recreate API and BFF immediately afterwards.
(base/'users.json').write_text(json.dumps(users));os.chown(base/'users.json',10001,10001);(base/'users.json').chmod(0o600)
c=json.loads((base/'console.json').read_text());c['authoring_owner']='lab-builder'
(base/'console.json').write_text(json.dumps(c));os.chown(base/'console.json',0,10001);(base/'console.json').chmod(0o440)
for path,label in [(root/'deploy/p1/.env','provider.env'),(root/'deploy/p5a1/compose.yaml','console-compose.yaml')]:
 b=root/'backups'/('p5a2-'+label+'.before')
 if not b.exists():b.write_bytes(path.read_bytes());b.chmod(0o600)
print(json.dumps({'backup':str(backup),'owner':'lab-builder','model_grant_explicit':True,'existing_access_code_preserved':True}))
