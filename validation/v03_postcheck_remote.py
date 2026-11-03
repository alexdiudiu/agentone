"""Read-only production health after an isolated rehearsal; no private content."""
import json
import argparse
from pathlib import Path
import subprocess

parser=argparse.ArgumentParser();parser.add_argument('--browser-agent',action='store_true');parser.add_argument('--browser-egress',action='store_true');args=parser.parse_args()

script='''import json,sqlite3,subprocess,urllib.request
from datetime import datetime,timezone
from pathlib import Path
report={'observed_at':datetime.now(timezone.utc).isoformat(),'scope':'read-only post-rehearsal production check'}
with urllib.request.urlopen('http://127.0.0.1:18100/health',timeout=5) as response:report['health']=json.load(response)
with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
 report['schema']=con.execute('SELECT max(version) FROM schema_version').fetchone()[0]
 report['active_executions']=con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]
 report['unreleased_leases']=con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
report['worker_paused']=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .State}}','agentone-provider-lab-worker-1'],text=True))['Paused']
report['services']={name:subprocess.run(['systemctl','is-active',name],capture_output=True,text=True).stdout.strip() for name in ['agentone-console-lab','agentone-provider-lab','agentone-vm-broker']}
report['cube_control_services']={name:subprocess.run(['systemctl','is-active',name],capture_output=True,text=True).stdout.strip() for name in ['cube-sandbox-cube-api','cube-sandbox-cube-templatecenter','cube-sandbox-cubemaster','cube-sandbox-mysql','cube-sandbox-cubeops']}
report['browser_instances']=len(subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.purpose=browser'],text=True).split())
report['candidate_apparmor_loaded']='agentone-browser-v1 ' in Path('/sys/kernel/security/apparmor/profiles').read_text()
print(json.dumps(report))
'''
result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=30)
if result.returncode:raise SystemExit('Postcheck transport failed')
report=json.loads(result.stdout)
target=Path(__file__).resolve().parents[1]/('evidence/v03/v33b2b1-postcheck.json' if args.browser_egress else 'evidence/v03/v33b2a-postcheck.json' if args.browser_agent else 'evidence/v03/v32b-postcheck.json')
target.write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
assert report['schema']==9 and report['health']['status']=='ok' and not report['worker_paused']
assert all(state=='active' for state in report['services'].values())
assert report['health']['worker_heartbeat_age'] is not None and report['health']['worker_heartbeat_age']<=10
if args.browser_egress:assert report['browser_instances']==0 and not report['candidate_apparmor_loaded']
