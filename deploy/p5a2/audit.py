"""Read-only final audit; public report contains no credential values or user content."""
import hashlib,json,sqlite3,subprocess,urllib.request
from pathlib import Path
root=Path('/opt/agent-one-lab');con=sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3');old=sqlite3.connect(root/'backups/provider-pre-p5a2.sqlite3')
c=json.loads(Path('/etc/agent-one-lab/console.json').read_text())
wid=c['workspace_id']
def workspace_snapshot(db):
 row=db.execute('SELECT revision FROM agent_workspaces WHERE id=?',(wid,)).fetchone()
 snap=db.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?',(wid,row[0])).fetchone()[0]
 return {'revision':row[0],'content_sha256':hashlib.sha256(snap.encode()).hexdigest()}
health=json.load(urllib.request.urlopen('http://127.0.0.1:18100/health'))
assert health['version']=='0.10.0' and health['revision']=='27ba2b853beeab79' and health['worker_heartbeat_age']<10
assert con.execute('SELECT max(version) FROM schema_version').fetchone()[0]==6
assert workspace_snapshot(con)==workspace_snapshot(old),'Preset changed since baseline; inspect concurrent user activity before claiming preservation'
assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
images={}
for role,name in [('api','agentone-provider-lab-api-1'),('worker','agentone-provider-lab-worker-1'),('console','agentone-console-lab-console-1')]:
 d=json.loads(subprocess.check_output(['docker','inspect',name]))[0];images[role]={'tag':d['Config']['Image'],'id':d['Image']}
 assert d['HostConfig']['ReadonlyRootfs'] and 'ALL' in d['HostConfig']['CapDrop']
 mounted={x['Destination']:x for x in d['Mounts']}
 assert ('/run/secrets/model.json' in mounted)==(role=='worker')
 if role in ('api','worker'):assert not mounted['/run/container-trust']['RW']
assert con.execute("SELECT count(*) FROM owner_grants WHERE owner='lab-builder'").fetchone()[0]==4
counts={t:con.execute('SELECT count(*) FROM '+t+" WHERE owner='lab-builder'").fetchone()[0] for t in ['agent_products','product_publications','agent_workspaces','memory_namespaces']}
report={'health':health,'schema':6,'images':images,'authoring_owner':c['authoring_owner'],'authoring_counts':counts,'preset_unchanged':True,'preset_workspace_revision':workspace_snapshot(con)['revision'],'active_leases':0,'nonterminal_executions':0,'model_mounted_worker_only':True,'container_trust_catalog_shared_read_only':True,'sqlite_quick_check':con.execute('PRAGMA quick_check').fetchone()[0]}
(root/'evidence/p5a2/final-audit.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
