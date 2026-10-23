"""Read-only P6 final audit. Baselines describe this rehearsal; never reset user data to match."""
import base64,hashlib,json,sqlite3,subprocess,urllib.request
from pathlib import Path
root=Path('/opt/agent-one-lab');private=Path('/etc/agent-one-lab');state=json.loads((private/'p6-operator.json').read_text());c=sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3');c.row_factory=sqlite3.Row
health=json.load(urllib.request.urlopen('http://127.0.0.1:18100/health'));assert health['version']=='0.11.0' and health['revision']=='c784517937ae158b' and health['worker_heartbeat_age']<10
assert c.execute('PRAGMA quick_check').fetchone()[0]=='ok'
assert c.execute('SELECT max(version) FROM schema_version').fetchone()[0]==6
for wid,b in state['baseline'].items():
 w=c.execute('SELECT revision FROM agent_workspaces WHERE id=?',(wid,)).fetchone()[0];files=c.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?',(wid,w)).fetchone()[0]
 assert w==b['revision'] and hashlib.sha256(files.encode()).hexdigest()==b['sha256'],('Baseline changed; inspect legitimate user activity',wid)
assert c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
assert c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
code="from provider.adapter import DockerAdapter;from provider.cube import CubeAdapter;from provider.vm import VMAdapter;import json;c=CubeAdapter();c.template();print(json.dumps({'container':len(DockerAdapter().list_managed()),'microvm':len(c.list_managed()),'vm':len(VMAdapter().list_managed())}))"
inventory=json.loads(subprocess.check_output(['docker','exec','agentone-provider-lab-worker-1','python','-c',code],text=True));assert not any(inventory.values())
assert not any(Path('/var/lib/libvirt/images/agentone/instances').iterdir())
images={}
for role,name in [('api','agentone-provider-lab-api-1'),('worker','agentone-provider-lab-worker-1'),('console','agentone-console-lab-console-1')]:
 d=json.loads(subprocess.check_output(['docker','inspect',name]))[0];images[role]={'tag':d['Config']['Image'],'id':d['Image']};assert d['HostConfig']['ReadonlyRootfs'] and 'ALL' in d['HostConfig']['CapDrop'];mounts={x['Destination']:x for x in d['Mounts']};assert ('/run/secrets/model.json' in mounts)==(role=='worker')
 if role in ('api','worker'):assert not mounts['/run/container-trust']['RW']
for name in ['agentone-provider-lab.service','agentone-console-lab.service','agentone-vm-broker.service']:
 assert subprocess.check_output(['systemctl','is-active',name],text=True).strip()=='active';assert subprocess.check_output(['systemctl','is-enabled',name],text=True).strip()=='enabled'
pub=state['publication'];w=c.execute('SELECT revision FROM agent_workspaces WHERE id=?',(pub['workspace_id'],)).fetchone()[0];files=json.loads(c.execute('SELECT files_json FROM workspace_snapshots WHERE workspace_id=? AND revision=?',(pub['workspace_id'],w)).fetchone()[0]);history=json.loads(base64.b64decode(files['history.json']))
backup=json.loads((root/'evidence/p6/backup-restore.json').read_text());reboot=json.loads((root/'evidence/p6/reboot.json').read_text());assert backup['passed'] and reboot['passed']
report={'health':health,'schema':6,'images':images,'prior_workspaces_unchanged':len(state['baseline']),'active_leases':0,'nonterminal_executions':0,'real_managed_instances':inventory,'vm_instance_directories':0,'all_units_active_enabled':True,'model_credentials_worker_only':True,'container_policy_read_only':True,'sqlite_quick_check':'ok','p6_publication_id':pub['id'],'p6_workspace_revision':w,'p6_successful_runs':history['runs'],'private_backup_files_verified':backup['files_verified'],'isolated_restore_passed':True,'actual_os_reboot_verified':reboot['before_boot_id']!=reboot['after_boot_id'],'recovery_containers_absent':True}
for name in ['agentone-p6-restore-api','agentone-p6-restore-worker']:assert subprocess.run(['docker','inspect',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode!=0
(root/'evidence/p6/final-audit.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
