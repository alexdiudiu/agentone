"""Read-only post-deployment status for the staged release, independent of v0.2 baseline checks."""
import json,subprocess
from pathlib import Path
root=Path(__file__).resolve().parents[1]
deploy=json.loads((root/'evidence/v03/v03-release-deployment.json').read_text())
script='expected='+repr({'revision':deploy['revision'],'images':deploy['images'],'backup':deploy['backup'],'backup_sha':deploy['database_backup_sha256']})+'\n'+r'''
import hashlib,json,sqlite3,subprocess,urllib.request
from pathlib import Path
from datetime import datetime,timezone
opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
def get(url):
 with opener.open(url,timeout=5) as r:return json.load(r)
r={'observed_at':datetime.now(timezone.utc).isoformat(),'health':get('http://127.0.0.1:18100/health')}
units=['agentone-console-lab','agentone-provider-lab','agentone-vm-broker','agentone-mcp-docs','cube-sandbox-control.target','cube-sandbox-mysql','cube-sandbox-cubemaster','cube-sandbox-cube-templatecenter','cube-sandbox-cube-api','cube-sandbox-cubeops','cube-sandbox-cubelet','cube-sandbox-cube-proxy','cube-sandbox-coredns','cube-sandbox-cube-egress','cube-sandbox-cube-lifecycle-manager','cube-sandbox-minio','cube-sandbox-redis','cube-sandbox-webui']
r['services']={u:subprocess.run(['systemctl','is-active',u],capture_output=True,text=True).stdout.strip() for u in units}
r['worker_paused']=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .State.Paused}}','agentone-provider-lab-worker-1'],text=True))
r['image_matches']={name:subprocess.check_output(['docker','inspect','--format','{{.Image}}',ref],text=True).strip()==expected['images']['console' if name=='console' else 'provider'] for name,ref in [('api','agentone-provider-lab-api-1'),('worker','agentone-provider-lab-worker-1'),('console','agentone-console-lab-console-1')]}
with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as c:
 r['schema']=c.execute('SELECT max(version) FROM schema_version').fetchone()[0]
 r['active_executions']=c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]
 r['unreleased_main']=c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
 r['unreleased_children']=c.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED'").fetchone()[0]
 r['providers']=c.execute('SELECT state,health FROM infra_providers').fetchall()
 r['ready_templates']=c.execute("SELECT count(*) FROM infra_template_versions WHERE state='READY'").fetchone()[0]
 r['reviewer_platform_permission']=c.execute("SELECT count(*) FROM owner_grants WHERE owner='v02-reviewer' AND permission='platform:manage'").fetchone()[0]==1
 r['developer_platform_permission']=c.execute("SELECT count(*) FROM owner_grants WHERE owner='v02-developer' AND permission='platform:manage'").fetchone()[0]>0
r['managed_containers']=len(subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).split())
r['private_networks']=len(subprocess.check_output(['docker','network','ls','-q','--filter','label=agentone.component=private-network'],text=True).split())
r['broker_empty']=subprocess.run(['docker','exec','agentone-provider-lab-worker-1','python','-c','from provider.vm import VMAdapter;assert VMAdapter().list_managed()==[]'],capture_output=True).returncode==0
value=get('http://127.0.0.1:3000/templates/tpl-89d2341fdf174a0bb6897b13');r['cube_ready']=value.get('status')=='READY' and bool(value.get('replicas')) and all(x.get('status')=='READY' for x in value['replicas'])
r['backup_matches']=hashlib.sha256((Path(expected['backup'])/'provider-consistent.sqlite3').read_bytes()).hexdigest()==expected['backup_sha']
active=json.loads(Path('/etc/agent-one-lab/v03-active-release.json').read_text());source=Path('/etc/systemd/system/agentone-vm-broker.service.d/30-v03-stage.conf').read_text().split('WorkingDirectory=',1)[1].strip();manifest=json.loads((Path(source)/'STAGE-RELEASE.json').read_text())
r['deployed_snapshot_matches']=all(hashlib.sha256((Path(source)/p).read_bytes()).hexdigest()==h for p,h in manifest['source_sha256'].items())
r['memory_ledger_valid']=subprocess.run(['docker','exec','agentone-provider-lab-api-1','python','-c','from provider.memory_forget import ForgetLedger;assert ForgetLedger.configured().read()[1]["seq"]>=1'],capture_output=True).returncode==0
r['browser_apparmor_loaded']='agentone-browser-v1 ' in Path('/sys/kernel/security/apparmor/profiles').read_text()
with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as c:
 services=[json.loads(row[0]) for row in c.execute("SELECT report_json FROM infra_registry_control WHERE resource_id LIKE 'capability-service:%'")]
 r['capability_services_healthy']=len(services)==4 and all(v.get('state')=='ENABLED' and v.get('health')=='HEALTHY' for v in services)
env=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .Config.Env}}','agentone-provider-lab-worker-1'],text=True));r['four_cpu_budget']='PROVIDER_CPU_BUDGET=4' in env
r['passed']=all([r['memory_ledger_valid'],r['browser_apparmor_loaded'],r['capability_services_healthy'],r['four_cpu_budget'],r['health'].get('revision')==expected['revision'],r['health'].get('product_version')=='0.3.0',r['health'].get('status')=='ok',isinstance(r['health'].get('worker_heartbeat_age'),(int,float)) and r['health']['worker_heartbeat_age']<30,all(v=='active' for v in r['services'].values()),not r['worker_paused'],all(r['image_matches'].values()),r['schema']==18,r['active_executions']==0,r['unreleased_main']==0,r['unreleased_children']==0,r['providers']==[('ACTIVE','HEALTHY')],r['ready_templates']==5,r['reviewer_platform_permission'],not r['developer_platform_permission'],r['managed_containers']==0,r['private_networks']==0,r['broker_empty'],r['cube_ready'],r['backup_matches'],r['deployed_snapshot_matches']])
print(json.dumps(r))
'''
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=90)
if r.returncode:raise SystemExit('Stage postcheck failed; private diagnostics not exported')
report=json.loads(r.stdout);(root/'evidence/v03/v03-release-postcheck.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2));raise SystemExit(not report['passed'])
