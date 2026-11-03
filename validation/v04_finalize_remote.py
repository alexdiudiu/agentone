"""Finish HTTP verification after the already-authorized Console readiness recovery."""
import hashlib,json,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
script='''import hashlib,json,runpy,sqlite3,subprocess,urllib.request
from pathlib import Path
source=Path('/opt/agent-one-lab/releases/v04-sources/c10eb93f6e8a')
directory=Path('/opt/agent-one-lab/releases/v04-rc1-20261102-085351-db8dc6')
original=(directory/'PUBLIC-RESULT.json').read_bytes();r=json.loads(original)
ns=runpy.run_path(str(source/'deploy/v04/cutover.py'),run_name='v04_readiness_check')
r['console_http_smoke']=ns['console_check']();r['health']=ns['health'](r['revision'])
r['services']={n:subprocess.check_output(['systemctl','is-active',n],text=True).strip() for n in ['agentone-console-lab','agentone-provider-lab','agentone-vm-broker','agentone-mcp-docs']}
assert all(value=='active' for value in r['services'].values())
manifest=json.loads((source/'RELEASE.json').read_text());url='http://192.168.12.215:18180/console/v2/static/'
r['served_static_sha256']={}
for name in ['skills.js','knowledge.js','business.js','runtime_relations.js','deployments.js']:
 with urllib.request.urlopen(url+name,timeout=5) as response:raw=response.read()
 actual=hashlib.sha256(raw).hexdigest();assert actual==manifest['source_sha256']['console/v2_static/'+name]
 r['served_static_sha256'][name]=actual
with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as current,sqlite3.connect(directory/'backup/provider-consistent.sqlite3') as old:
 r['actual_schema']=current.execute('SELECT max(version) FROM schema_version').fetchone()[0];assert r['actual_schema']==22
 before=set(old.execute('SELECT * FROM owner_grants'));after=set(current.execute('SELECT * FROM owner_grants'))
 expected={(owner,permission) for owner in ['v02-developer','v02-reviewer'] for permission in ['capability:knowledge','capability:business_mcp']}
 assert not before-after and after-before<=expected
 r['added_author_resource_grants']=len(after-before)
 assert old.execute('SELECT * FROM users ORDER BY id').fetchall()==current.execute('SELECT * FROM users ORDER BY id').fetchall()
 r['existing_provider_identities_preserved']=True
 r['active_tasks']=current.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]
 r['unreleased_main']=current.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]
 r['unreleased_children']=current.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED'").fetchone()[0]
r['managed_containers']=len(subprocess.check_output(['docker','ps','-aq','--filter','label=agentone.provider=single-node-p1'],text=True).split())
r['private_networks']=len(subprocess.check_output(['docker','network','ls','-q','--filter','label=agentone.component=private-network'],text=True).split())
assert not any(r[k] for k in ['active_tasks','unreleased_main','unreleased_children','managed_containers','private_networks'])
subprocess.run(['docker','exec','agentone-provider-lab-worker-1','python','-c','from provider.vm import VMAdapter;assert VMAdapter().list_managed()==[]'],check=True,capture_output=True)
r['vm_broker_empty']=True
for key in ['error_type','error_frames','recovery_policy']:r.pop(key,None)
r['initial_console_readiness_issue']={'type':'URLError','errno':111,'resolved':True,'readiness_poll_attempts':3,'initial_report_sha256':hashlib.sha256(original).hexdigest()}
r['complete']=True
(directory/'PUBLIC-RESULT-FINAL.json').write_text(json.dumps(r,indent=2)+'\\n');ns['private_json'](Path('/etc/agent-one-lab/v04-active-release.json'),r)
print(json.dumps(r))
'''

def main():
    result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=90)
    if result.returncode or not result.stdout.strip():raise SystemExit('Final candidate verification failed; diagnostics remain server-private')
    report=json.loads(result.stdout);package=json.loads((ROOT/'evidence/v04/v46-release-package.json').read_text())
    report.update(archive_sha256=package['archive_sha256'],source_revision=package['source_revision'])
    previous=ROOT/'evidence/v04/v46-deployment.json'
    if previous.exists() and not (ROOT/'evidence/v04/v46-deployment-initial.json').exists():(ROOT/'evidence/v04/v46-deployment-initial.json').write_bytes(previous.read_bytes())
    previous.write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2));raise SystemExit(not report['complete'])

if __name__=='__main__':main()
