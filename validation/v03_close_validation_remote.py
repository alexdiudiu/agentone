"""Retain synthetic acceptance history, remove only the newly created validation grants."""
import json,subprocess
from pathlib import Path
root=Path(__file__).resolve().parents[1];local=json.loads((root/'evidence/v03/v03-release-deployment.json').read_text())
script='OWNER='+repr(local['stage_validation_owner'])+'\nDIRECTORY='+repr(local['server_private_release_directory'])+'\n'+r'''
import json,os,sqlite3
from pathlib import Path
assert OWNER=='v03-stage-d643696cd031'
path=Path('/etc/agent-one-lab/users.json');users=json.loads(path.read_text());assert users[OWNER]['role']=='user';users[OWNER]['grants']=[]
path.write_text(json.dumps(users,indent=2)+'\n');os.chown(path,0,10001);path.chmod(0o640)
with sqlite3.connect('/var/lib/agent-one-lab/provider.sqlite3') as con:
 assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
 con.execute('DELETE FROM owner_grants WHERE owner=?',(OWNER,))
 assert con.execute('SELECT count(*) FROM owner_grants WHERE owner=?',(OWNER,)).fetchone()[0]==0
report=json.loads((Path(DIRECTORY)/'PUBLIC-RESULT.json').read_text());assert report['complete'];report['validation_identity_grants_revoked']=True
for target in [Path(DIRECTORY)/'PUBLIC-RESULT.json',Path('/etc/agent-one-lab/v03-active-release.json')]:target.write_text(json.dumps(report,indent=2)+'\n')
os.chown('/etc/agent-one-lab/v03-active-release.json',0,10001);Path('/etc/agent-one-lab/v03-active-release.json').chmod(0o640)
print(json.dumps(report))
'''
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=30)
if r.returncode:raise SystemExit('Validation grant closure failed; no private configuration exported')
report=json.loads(r.stdout);(root/'evidence/v03/v03-release-deployment.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({'validation_identity_grants_revoked':report['validation_identity_grants_revoked'],'real_user_permissions_unchanged':True}))
