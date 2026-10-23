"""Read-only P5B release audit. Historical baseline comparisons must not reset user data."""
import hashlib,json,sqlite3,subprocess,urllib.request
from pathlib import Path
root=Path('/opt/agent-one-lab');private=Path('/etc/agent-one-lab');state=json.loads((private/'p5b-operator.json').read_text());c=sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3');c.row_factory=sqlite3.Row
health=json.load(urllib.request.urlopen('http://127.0.0.1:18100/health'));assert health['version']=='0.11.0' and health['revision']=='c784517937ae158b' and health['worker_heartbeat_age']<10
assert c.execute('SELECT max(version) FROM schema_version').fetchone()[0]==6
for wid,baseline in state['baseline'].items():
 w=c.execute('SELECT revision FROM agent_workspaces WHERE id=?',(wid,)).fetchone()
 snap=c.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?',(wid,w['revision'])).fetchone()[0]
 assert w['revision']==baseline['revision'] and hashlib.sha256(snap.encode()).hexdigest()==baseline['sha256'],('Prior workspace changed; inspect user activity',wid)
assert c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
assert c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
images={}
for role,name in [('api','agentone-provider-lab-api-1'),('worker','agentone-provider-lab-worker-1'),('console','agentone-console-lab-console-1')]:
 d=json.loads(subprocess.check_output(['docker','inspect',name]))[0];images[role]={'tag':d['Config']['Image'],'id':d['Image']}
 assert d['HostConfig']['ReadonlyRootfs'] and 'ALL' in d['HostConfig']['CapDrop']
 mounts={x['Destination']:x for x in d['Mounts']};assert ('/run/secrets/model.json' in mounts)==(role=='worker')
 if role in ('api','worker'):assert not mounts['/run/container-trust']['RW']
assert c.execute("SELECT count(*) FROM owner_grants WHERE owner='lab-builder' AND permission='workspace_write'").fetchone()[0]==1
wid=state['publication']['workspace_id'];w=c.execute('SELECT revision FROM agent_workspaces WHERE id=?',(wid,)).fetchone();snap=json.loads(c.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?',(wid,w['revision'])).fetchone()[0])
import base64
history=json.loads(base64.b64decode(snap['history.json']));stats=json.loads(base64.b64decode(snap['stats.json']))
model_calls=c.execute("SELECT status,count(*) n FROM external_calls WHERE kind='model' AND execution_id IN (SELECT id FROM infra_executions WHERE json_extract(request_json,'$._agent.session_id')=?) GROUP BY status",(state['publication']['session_id'],)).fetchall()
report={'health':health,'schema':6,'images':images,'prior_workspaces_unchanged':len(state['baseline']),'active_leases':0,'nonterminal_executions':0,'model_credentials_worker_only':True,'container_policy_read_only':True,'workspace_write_explicit':True,'csv_product_id':state['product']['id'],'csv_publication_id':state['publication']['id'],'csv_workspace_revision':w['revision'],'csv_successful_runs':history['runs'],'csv_rows':stats['rows'],'csv_amount_sum':stats['numeric']['amount']['sum'],'model_calls_by_status':{x['status']:x['n'] for x in model_calls},'sqlite_quick_check':c.execute('PRAGMA quick_check').fetchone()[0]}
(root/'evidence/p5b/final-audit.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
