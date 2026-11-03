"""Recover sanitized candidate evidence without re-executing any task or model call."""
import argparse,hashlib,json,re,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def main():
    p=argparse.ArgumentParser();p.add_argument('--directory',required=True);args=p.parse_args()
    if not re.fullmatch(r'/opt/agent-one-lab/rehearsals/v46-[0-9]{8}-[0-9]{6}-[a-f0-9]{6}',args.directory):p.error('Invalid candidate directory')
    script='DIRECTORY='+repr(args.directory)+'\n'+'''
import hashlib,json,sqlite3,subprocess,urllib.request
from pathlib import Path
p=Path(DIRECTORY)
r={'scope':'isolated V4-6 candidate; no production cutover','server_private_directory':str(p),'production_database_read_only':True,'summary_reconstructed_from_separate_evidence':True,'initial_transport_summary_missing':True}
for key,name in [('migration','migration/migration-result.json'),('resources','data/resource-result.json'),('fresh_process_recovery','data/resource-recovery.json')]:
 f=p/name;r[key]=json.loads(f.read_text())
r['evidence_file_sha256']={name:hashlib.sha256((p/name).read_bytes()).hexdigest() for name in ['migration/migration-result.json','data/resource-result.json','data/resource-recovery.json']}
worker=json.loads(subprocess.check_output(['docker','inspect','agentone-provider-lab-worker-1'],text=True))[0]
r['dependency_image_id']=worker['Image'];r['production_worker_paused_after']=worker['State']['Paused'];r['production_worker_running_after']=worker['State']['Running']
r['production_services']={n:subprocess.check_output(['systemctl','is-active',n],text=True).strip() for n in ['agentone-console-lab','agentone-provider-lab','agentone-vm-broker','agentone-mcp-docs']}
with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as c:
 r['production_schema_after']=c.execute('SELECT max(version) FROM schema_version').fetchone()[0]
 r['active_production_tasks']=c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]
 r['production_unreleased_main']=c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
 r['production_unreleased_children']=c.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED'").fetchone()[0]
with urllib.request.urlopen('http://127.0.0.1:18100/health',timeout=5) as response:health=json.load(response)
r['production_health']={k:health.get(k) for k in ['status','revision','product_version','worker_heartbeat_age']}
source=Path('/etc/systemd/system/agentone-vm-broker.service.d/30-v03-stage.conf').read_text().split('WorkingDirectory=',1)[1].strip();manifest=json.loads((Path(source)/'STAGE-RELEASE.json').read_text())
r['production_source_unchanged']=all(hashlib.sha256((Path(source)/name).read_bytes()).hexdigest()==sha for name,sha in manifest['source_sha256'].items())
r['production_managed_containers']=len(subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).split())
r['production_private_networks']=len(subprocess.check_output(['docker','network','ls','-q','--filter','label=agentone.component=private-network'],text=True).split())
r['production_broker_empty']=subprocess.run(['docker','exec','agentone-provider-lab-worker-1','python','-c','from provider.vm import VMAdapter;assert VMAdapter().list_managed()==[]'],capture_output=True).returncode==0
r['passed']=all([r['migration']['passed'],r['migration']['to_schema']==22,r['resources']['passed'],r['resources']['model_calls']<=6,r['fresh_process_recovery']['passed'],not r['production_worker_paused_after'],r['production_worker_running_after'],r['production_schema_after']==18,r['production_source_unchanged'],r['production_broker_empty'],r['production_health']['status']=='ok',r['production_health']['revision']=='agentone-v0.3.0-d643696cd031',r['production_health']['worker_heartbeat_age']<30,all(v=='active' for v in r['production_services'].values()),not any(r[k] for k in ['active_production_tasks','production_unreleased_main','production_unreleased_children','production_managed_containers','production_private_networks'])])
(p/'PUBLIC-RESULT-RECOVERED.json').write_text(json.dumps(r,indent=2)+'\\n')
print(json.dumps(r))
'''
    result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=60)
    if result.returncode or not result.stdout.strip():raise SystemExit('Read-only candidate postcheck failed; private diagnostics not exported')
    report=json.loads(result.stdout);package=json.loads((ROOT/'evidence/v04/v46-candidate-package.json').read_text())
    report.update(archive_sha256=package['archive_sha256'],source_sha256=package['source_sha256'])
    (ROOT/'evidence/v04/v46-runtime.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2));raise SystemExit(not report['passed'])

if __name__=='__main__':main()
