"""Initial P5B operator setup, preserving prior credentials/data, no secret output."""
import hashlib,json,os,sqlite3
from pathlib import Path
root=Path('/opt/agent-one-lab');private=Path('/etc/agent-one-lab');c=sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3');c.row_factory=sqlite3.Row
assert c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
assert c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
backup=root/'backups/provider-pre-p5b.sqlite3'
if not backup.exists():
 target=sqlite3.connect(backup);c.backup(target);target.close();backup.chmod(0o600)
 assert sqlite3.connect(backup).execute('PRAGMA quick_check').fetchone()[0]=='ok'
for src,label in [(private/'users.json','users.json'),(root/'deploy/p1/.env','provider.env'),(root/'deploy/p5a1/compose.yaml','console-compose.yaml')]:
 dst=root/'backups'/('p5b-'+label+'.before')
 if not dst.exists():dst.write_bytes(src.read_bytes());dst.chmod(0o600)
journal=private/'p5b-operator.json'
if not journal.exists():
 config=json.loads((private/'console.json').read_text());refs=[config['workspace_id']]+[x[0] for x in c.execute("SELECT r.workspace_id FROM product_publications p JOIN agent_service_revisions r ON r.id=p.revision_id WHERE p.owner='lab-builder'")]
 baseline={}
 for ref in refs:
  row=c.execute('SELECT revision FROM agent_workspaces WHERE id=?',(ref,)).fetchone();snapshot=c.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?',(ref,row[0])).fetchone()[0]
  baseline[ref]={'revision':row[0],'sha256':hashlib.sha256(snapshot.encode()).hexdigest()}
 journal.write_text(json.dumps({'baseline':baseline}));journal.chmod(0o600)
users=json.loads((private/'users.json').read_text());grants=users['lab-builder']['grants']
if 'workspace_write' not in grants:grants.append('workspace_write')
(private/'users.json').write_text(json.dumps(users));os.chown(private/'users.json',10001,10001);(private/'users.json').chmod(0o600)
print(json.dumps({'backup':str(backup),'workspace_write_granted':'lab-builder','baseline_workspaces':len(json.loads(journal.read_text())['baseline'])}))
