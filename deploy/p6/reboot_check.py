"""Explicit P6 reboot preflight + persisted boot evidence. Not a recurring restart job."""
import base64,json,sqlite3,subprocess,sys,time,urllib.error,urllib.request
from pathlib import Path
ROOT=Path('/opt/agent-one-lab');PRIVATE=Path('/etc/agent-one-lab');journal=PRIVATE/'p6-operator.json';state=json.loads(journal.read_text());live=Path('/var/lib/agent-one-lab');current=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
units=['agentone-provider-lab.service','agentone-console-lab.service','agentone-vm-broker.service']

def idle():
 c=sqlite3.connect(live/'provider.sqlite3')
 assert c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
 assert c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0;c.close()
def inventory():
 code="from provider.adapter import DockerAdapter;from provider.cube import CubeAdapter;from provider.vm import VMAdapter;import json;c=CubeAdapter();c.template();print(json.dumps({'container':len(DockerAdapter().list_managed()),'microvm':len(c.list_managed()),'vm':len(VMAdapter().list_managed()),'all_cube_sandboxes':len(c.request('GET','/sandboxes'))}))"
 return json.loads(subprocess.check_output(['docker','exec','agentone-provider-lab-worker-1','python','-c',code],text=True))
def call(path,body=None,key=None):
 u=json.loads((PRIVATE/'users.json').read_text());h={'Authorization':'Bearer '+u['p6-check']['token']}
 if body is not None:h['Content-Type']='application/json'
 if key:h['Idempotency-Key']=key
 req=urllib.request.Request('http://127.0.0.1:18100'+path,headers=h,data=json.dumps(body).encode() if body is not None else None)
 with urllib.request.urlopen(req,timeout=20) as r:return json.load(r)

if sys.argv[1]=='before':
 assert 'reboot' not in state,'Reboot already requested; use after, never blindly reboot twice'
 idle();counts=inventory();assert not any(counts.values()),counts
 assert not subprocess.check_output(['virsh','list','--name'],text=True).strip(),'Other active domains'
 known={'agentone-provider-lab-api-1','agentone-provider-lab-worker-1','agentone-console-lab-console-1','cube-egress','cube-webui','cube-lifecycle-manager','cube-proxy','cube-sandbox-mysql','cube-proxy-coredns','cube-sandbox-redis','cube-sandbox-minio'}
 running=set(subprocess.check_output(['docker','ps','--format','{{.Names}}'],text=True).splitlines());assert running<=known,('Other containers active',sorted(running-known))
 assert all(subprocess.check_output(['systemctl','is-enabled',u],text=True).strip()=='enabled' for u in units)
 assert (ROOT/'backups/p6-full/COMPLETE').exists() and json.loads((ROOT/'evidence/p6/backup-restore.json').read_text())['passed']
 for unit in ['agentone-console-lab.service','agentone-provider-lab.service']:subprocess.run(['systemctl','stop',unit],check=True)
 try:idle()
 except BaseException:
  for unit in ['agentone-provider-lab.service','agentone-console-lab.service']:subprocess.run(['systemctl','start',unit],check=True)
  raise
 state['reboot']={'before_boot_id':current,'requested_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'preflight_inventory':counts};journal.write_text(json.dumps(state));journal.chmod(0o600)
 print('P6 REBOOT REQUESTED: idle verified; backup and isolated restore passed; units enabled',flush=True)
 subprocess.run(['systemctl','reboot'],check=True)
elif sys.argv[1]=='after':
 assert state['reboot']['before_boot_id']!=current,'OS boot ID has not changed'
 for unit in units:assert subprocess.check_output(['systemctl','is-active',unit],text=True).strip()=='active'
 idle();counts=inventory();assert not any(counts.values())
 p=call('/agentone/v1/publications/'+state['publication']['id']);assert p['workspace']['revision'] in (2,3)
 body={'expected_workspace_revision':2,'input':{'question':'请通过统计工具验证重启后的历史接续，生成简短中文报告。'}}
 d=call('/agentone/v1/publications/'+state['publication']['id']+'/executions',body,'p6-post-reboot')
 for _ in range(300):
  d=call('/api/v1/executions/'+d['id'])
  if d['state'] in ('SUCCEEDED','FAILED','CANCELED') and all(x['state']=='RELEASED' for x in d['leases']):break
  time.sleep(.4)
 assert d['state']=='SUCCEEDED',d.get('error')
 a=next(x for x in call('/api/v1/executions/'+d['id']+'/artifacts') if x['name']=='result.json');r=call('/api/v1/artifacts/'+a['id']+'/download')['result'];assert r['runs']==2 and r['previous_workspace_runs']==1 and r['previous_memory']['runs']==1 and r['statistics']['numeric']['amount']['sum']=='400'
 report={'passed':True,'before_boot_id':state['reboot']['before_boot_id'],'after_boot_id':current,'reboot_requested_utc':state['reboot']['requested_utc'],'verified_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime()),'all_units_active_enabled':True,'preflight_inventory':state['reboot']['preflight_inventory'],'post_reboot_inventory':inventory(),'post_reboot_execution_id':d['id'],'runs':r['runs'],'previous_workspace_runs':r['previous_workspace_runs'],'previous_memory_runs':r['previous_memory']['runs'],'real_model_calls':sum(x['kind']=='model' for x in r['trace']),'resources_released':True}
 (ROOT/'evidence/p6/reboot.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
else:raise SystemExit('Use before or after')
