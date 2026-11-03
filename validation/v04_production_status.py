"""Read-only production baseline check after the isolated V4-2C rehearsal."""
import json,subprocess
from pathlib import Path
script='''import json,sqlite3,subprocess,urllib.request,hashlib
from pathlib import Path
with urllib.request.urlopen('http://127.0.0.1:18100/health',timeout=5) as response:health=json.load(response)
r={'health':{k:health.get(k) for k in ['status','revision','product_version','worker_heartbeat_age']}}
with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as c:
 r['schema']=c.execute('SELECT max(version) FROM schema_version').fetchone()[0]
 r['active_executions']=c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]
 r['unreleased_main']=c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
 r['unreleased_children']=c.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED'").fetchone()[0]
r['worker_paused']=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .State}}','agentone-provider-lab-worker-1'],text=True))['Paused']
r['managed_containers']=len(subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).split())
r['private_networks']=len(subprocess.check_output(['docker','network','ls','-q','--filter','label=agentone.component=private-network'],text=True).split())
r['broker_empty']=subprocess.run(['docker','exec','agentone-provider-lab-worker-1','python','-c','from provider.vm import VMAdapter;assert VMAdapter().list_managed()==[]'],capture_output=True).returncode==0
source=Path('/etc/systemd/system/agentone-vm-broker.service.d/30-v03-stage.conf').read_text().split('WorkingDirectory=',1)[1].strip();manifest=json.loads((Path(source)/'STAGE-RELEASE.json').read_text())
r['deployed_source_unchanged']=all(hashlib.sha256((Path(source)/p).read_bytes()).hexdigest()==h for p,h in manifest['source_sha256'].items())
r['services']={n:subprocess.check_output(['systemctl','is-active',n],text=True).strip() for n in ['agentone-console-lab','agentone-provider-lab','agentone-vm-broker','agentone-mcp-docs']}
r['passed']=all([r['health']['status']=='ok',r['health']['revision']=='agentone-v0.3.0-d643696cd031',r['health']['worker_heartbeat_age']<30,r['schema']==18,r['deployed_source_unchanged'],not r['worker_paused'],r['broker_empty'],not any(r[k] for k in ['active_executions','unreleased_main','unreleased_children','managed_containers','private_networks']),all(v=='active' for v in r['services'].values())])
print(json.dumps(r))
'''
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=60)
if r.returncode:raise SystemExit('Production read-only check failed; private diagnostics not exported')
report=json.loads(r.stdout);root=Path(__file__).resolve().parents[1]
(root/'evidence/v04/v42c-production-postcheck.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2));raise SystemExit(not report['passed'])
