import json,subprocess
from pathlib import Path
root=Path(__file__).resolve().parents[1];before=json.loads((root/'evidence/v03/v03-release-deployment.json').read_text())
script='RELEASE='+repr(before['server_private_release_directory'])+'\n'+r'''
import hashlib,json,subprocess
from pathlib import Path
p=Path(RELEASE);r=json.loads((p/'PUBLIC-RESULT.json').read_text());source=Path('/opt/agent-one-lab/releases/stage-sources')/r['source_revision']
assert not r['complete']
subprocess.run(['systemctl','stop','agentone-provider-lab'],check=True,capture_output=True)
old=r['images']['provider'];base='agentone-release-repair-base:'+r['source_revision'];subprocess.run(['docker','tag',old,base],check=True,capture_output=True)
asset=source/'deploy/v03/browser.apparmor';manifest=json.loads((source/'STAGE-RELEASE.json').read_text());assert hashlib.sha256(asset.read_bytes()).hexdigest()==manifest['source_sha256']['deploy/v03/browser.apparmor']
recipe=p/'Provider-asset-repair.Dockerfile';recipe.write_text('FROM '+base+'\nCOPY --chown=10001:10001 deploy/v03/browser.apparmor /app/deploy/v03/browser.apparmor\n')
tag='agentone-provider-lab:v03-release-'+r['source_revision']+'-assets'
with (p/'asset-repair-build.log').open('w') as log:subprocess.run(['docker','build','--pull=false','--network','none','-f',str(recipe),'-t',tag,str(source)],check=True,stdout=log,stderr=subprocess.STDOUT,timeout=120)
new=subprocess.check_output(['docker','image','inspect',tag,'--format','{{.Id}}'],text=True).strip()
code='from provider.browser_published import PublishedBrowser;assert PublishedBrowser.__new__(PublishedBrowser).implementation_sha256.startswith("sha256:")'
subprocess.run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001',new,'python','-c',code],check=True,capture_output=True,timeout=30)
env=Path('/opt/agent-one-lab/deploy/p1/.env');lines=env.read_text().splitlines();assert sum(line.startswith('PROVIDER_IMAGE=') for line in lines)==1
env.write_text('\n'.join('PROVIDER_IMAGE='+new if line.startswith('PROVIDER_IMAGE=') else line for line in lines)+'\n')
r['image_repair']={'parent_image':old,'included_frozen_asset':'deploy/v03/browser.apparmor','asset_sha256':manifest['source_sha256']['deploy/v03/browser.apparmor'],'repair_recipe_sha256':hashlib.sha256(recipe.read_bytes()).hexdigest(),'nonroot_runtime_fingerprint_selfcheck':True}
r['images']['provider']=new;(p/'PUBLIC-RESULT.json').write_text(json.dumps(r,indent=2)+'\n');print(json.dumps(r))
'''
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=180)
if r.returncode:raise SystemExit('Asset repair failed; private build logs retained on server')
report=json.loads(r.stdout);(root/'evidence/v03/v03-release-deployment.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({'provider_image':report['images']['provider'],'repair':report['image_repair']}))
