"""Read-only post-reboot status; never exports credentials or DB content."""
import hashlib
import json
from pathlib import Path
import subprocess

script=r'''
import json,sqlite3,subprocess,urllib.request
from pathlib import Path
from datetime import datetime,timezone
report={'observed_at':datetime.now(timezone.utc).isoformat(),'scope':'read-only post-user-reboot recovery status'}
units=['agentone-console-lab','agentone-provider-lab','agentone-vm-broker','cube-sandbox-control.target','cube-sandbox-mysql','cube-sandbox-cubemaster','cube-sandbox-cube-templatecenter','cube-sandbox-cube-api','cube-sandbox-cubeops','cube-sandbox-cubelet','cube-sandbox-cube-proxy','cube-sandbox-coredns','cube-sandbox-cube-egress','cube-sandbox-cube-lifecycle-manager','cube-sandbox-minio','cube-sandbox-redis','cube-sandbox-webui']
report['services']={u:subprocess.run(['systemctl','is-active',u],capture_output=True,text=True).stdout.strip() for u in units}
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
for name,url in [('provider','http://127.0.0.1:18100/health'),('console','http://192.168.12.215:18180/console/v2/'),('cube_template','http://127.0.0.1:3000/templates/tpl-89d2341fdf174a0bb6897b13')]:
 try:
  with opener.open(url,timeout=5) as response:
   if name=='provider':report[name]=json.load(response)
   elif name=='console':report[name]={'http_status':response.status}
   else:
    value=json.load(response)
    report[name]={'status':value.get('status'),'fingerprint_matches':value.get('createRequest',{}).get('annotations',{}).get('cube.master.template.spec_fingerprint')=='98f409dec64d4e7e43c4ff3fe79876360d9e0fa009e26c9c994d900a55264039','replicas_ready':bool(value.get('replicas')) and all(x.get('status')=='READY' and x.get('spec')=='cpu=2000m,mem=2000Mi' for x in value.get('replicas',[]))}
 except Exception as error:report[name]={'error_type':type(error).__name__}
with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
 report['schema']=con.execute('SELECT max(version) FROM schema_version').fetchone()[0]
 report['active_executions']=con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]
 report['unreleased_leases']=con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
report['live_restore_enabled']=json.loads(subprocess.check_output(['docker','info','--format','{{json .LiveRestoreEnabled}}'],text=True))
report['running_containers']=[]
report['all_docker_objects_inspectable']=all(subprocess.run(['docker','inspect',ref],capture_output=True).returncode==0 for ref in subprocess.check_output(['docker','ps','-aq','--no-trunc'],text=True).split())
for ref in subprocess.check_output(['docker','ps','-q'],text=True).split():
 value=json.loads(subprocess.check_output(['docker','inspect',ref],text=True))[0]
 report['running_containers'].append({'name':value['Name'].lstrip('/'),'image_id':value['Image'],'restart_policy':value['HostConfig']['RestartPolicy']['Name']})
report['worker_paused']=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .State}}','agentone-provider-lab-worker-1'],text=True))['Paused']
legacy=subprocess.run(['docker','exec','agentone-provider-lab-worker-1','python','-c','import json;from provider.vm import VMAdapter;print(json.dumps({"managed_instances":len(VMAdapter().list_managed())}))'],capture_output=True,text=True,timeout=35)
report['live_vm_broker']={'responsive':legacy.returncode==0}
if legacy.returncode==0:report['live_vm_broker'].update(json.loads(legacy.stdout))
try:
 value=json.loads(subprocess.check_output(['docker','inspect','cube-sandbox-mysql'],text=True))[0]
 report['mysql']={'healthy':value['State'].get('Health',{}).get('Status')=='healthy','original_image_matches':value['Image']=='sha256:7dcddc01f13bab2f15cde676d44d01f61fc9f99fe7785e86196dfc07d358ae2b','original_volume_matches':any(x.get('Name')=='support_cube-sandbox-mysql-data' and x.get('Destination')=='/var/lib/mysql' for x in value['Mounts'])}
except Exception as error:report['mysql']={'error_type':type(error).__name__}
ref='efe8fed344799f2950245a1608373e305c98cd10081033c750fb7737d4ca6d5c'
ids=subprocess.check_output(['docker','ps','-aq','--no-trunc','--filter','label=com.docker.compose.project=support','--filter','label=com.docker.compose.service=mysql'],text=True).split()
inspect=subprocess.run(['docker','container','inspect',ref],capture_output=True,text=True)
report['mysql_ghost']={'listed':ref in ids,'inspectable':inspect.returncode==0}
backup=Path('/opt/agent-one-lab/recovery/cube-mysql-20261027-033426/PUBLIC-RESULT.json')
if backup.is_file():
 value=json.loads(backup.read_text())
 report['private_backup']={key:value[key] for key in ['server_private_backup_directory','backup_bytes','backup_sha256','volume']}
report['original_release_matches']=report['schema']==9 and report['provider'].get('revision')=='agentone-v0.2.0-f0696443b004'
age=report['provider'].get('worker_heartbeat_age')
report['worker_heartbeat_fresh']=isinstance(age,(int,float)) and 0<=age<30
report['safe_to_continue_development']=bool(all(report['services'][u]=='active' for u in units) and report['provider'].get('status')=='ok' and report['console'].get('http_status')==200 and report['cube_template'].get('status')=='READY' and report['cube_template'].get('fingerprint_matches') and report['cube_template'].get('replicas_ready') and not report['worker_paused'] and report['worker_heartbeat_fresh'] and report['original_release_matches'] and report['all_docker_objects_inspectable'] and all(report['mysql'].get(key) for key in ['healthy','original_image_matches','original_volume_matches']) and not report['mysql_ghost']['listed'] and report['live_vm_broker']['responsive'])
print(json.dumps(report))
'''
compile(script,'<reboot-status>','exec')
result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=60)
if result.returncode:raise SystemExit('Reboot status transport failed')
report=json.loads(result.stdout)
report['checker_sha256']=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
(Path(__file__).resolve().parents[1]/'evidence/v03/v33-reboot-status.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
