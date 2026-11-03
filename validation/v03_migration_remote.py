"""Safe subset: migrate a private SQLite backup; no pause, sockets or workloads."""
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

root = Path(__file__).resolve().parents[1]
files = [p for p in (root / 'provider').glob('*') if p.is_file() and p.suffix in {'.py', '.json', '.lock'}]
files += [root / 'validation/v03_candidate_migration.py']
buffer = io.BytesIO()
with zipfile.ZipFile(buffer, 'w') as archive:
    for file in files:
        archive.writestr(str(file.relative_to(root)), file.read_bytes())
encoded = base64.b64encode(buffer.getvalue()).decode()
script = '''import base64,io,json,os,shutil,sqlite3,subprocess,tempfile,zipfile
from pathlib import Path
from datetime import datetime,timezone
os.umask(0o077)
directory=Path(tempfile.mkdtemp(prefix='v03-migration-only-',dir='/opt/agent-one-lab/rehearsals'))
source=directory/'source';source.mkdir(mode=0o755)
zipfile.ZipFile(io.BytesIO(base64.b64decode(%r))).extractall(source)
for parent,dirs,files in os.walk(source):
 os.chmod(parent,0o755)
 for file in files:os.chmod(os.path.join(parent,file),0o644)
data=directory/'migration';data.mkdir(mode=0o700);os.chown(data,10001,10001)
live_root=Path('/var/lib/agent-one-lab')
with sqlite3.connect('file:'+str(live_root/'provider.sqlite3')+'?mode=ro',uri=True) as live,sqlite3.connect(data/'provider.sqlite3') as target:live.backup(target)
if (live_root/'artifacts').exists():shutil.copytree(live_root/'artifacts',data/'artifacts',symlinks=True)
for file in data.rglob('*'):os.chown(file,10001,10001,follow_symlinks=False)
image=subprocess.check_output(['docker','inspect','--format','{{.Image}}','agentone-provider-lab-worker-1'],text=True).strip()
name='v03-migration-'+directory.name.rsplit('-',1)[-1]
command=['docker','run','--rm','--name',name,'--network','none','--read-only','--workdir','/candidate','--user','10001:10001','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','128m','--cpus','0.25','--pids-limit','32','--tmpfs','/tmp:size=16m','--mount','type=bind,src='+str(source)+',dst=/candidate,readonly','--mount','type=bind,src='+str(data)+',dst=/data','-e','PROVIDER_DATA=/data',image,'python','-m','validation.v03_candidate_migration']
report={'observed_at':datetime.now(timezone.utc).isoformat(),'scope':'private consistent copy migration only; no pause, backend sockets or real task execution','server_private_directory':str(directory),'dependency_image_id':image}
try:
 with (directory/'migration.log').open('w') as log:subprocess.run(command,check=True,stdout=log,stderr=subprocess.STDOUT,text=True,timeout=60)
 report['migration']=json.loads((data/'migration-result.json').read_text());report['passed']=True
except Exception as e:
 subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 report['passed']=False;report['error']=type(e).__name__
report['services']={name:subprocess.run(['systemctl','is-active',name],capture_output=True,text=True).stdout.strip() for name in ['agentone-console-lab','agentone-provider-lab','agentone-vm-broker']}
report['production_worker_paused']=json.loads(subprocess.check_output(['docker','inspect','--format','{{json .State}}','agentone-provider-lab-worker-1'],text=True))['Paused']
(directory/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\\n')
print(json.dumps(report))
''' % encoded
compile(script, '<migration-only-remote>', 'exec')
result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', 'root@192.168.12.215', 'python3 -'],
                        input=script, capture_output=True, text=True, timeout=120)
if result.returncode:
    raise SystemExit('Migration-only orchestration failed: ' + str(result.returncode) + '\n' + result.stderr[-2000:])
report = json.loads(result.stdout)
report['source_sha256'] = {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
(root / 'evidence/v03/v31b3-migration-only.json').write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps({k: v for k, v in report.items() if k != 'source_sha256'}, indent=2))
raise SystemExit(not report.get('passed'))
