"""Read-only to production; networkless isolated restoration with synthetic data."""
import base64,hashlib,io,json,subprocess,zipfile
from pathlib import Path
root=Path(__file__).resolve().parents[1]
files=list((root/'provider').glob('*.py'))+[root/'validation/v03_candidate_memory_restore.py']
buffer=io.BytesIO()
with zipfile.ZipFile(buffer,'w') as archive:
    for p in files:archive.writestr(str(p.relative_to(root)),p.read_bytes())
script='ARCHIVE='+repr(base64.b64encode(buffer.getvalue()).decode())+'\n'+r'''
import base64,io,json,os,subprocess,tempfile,zipfile
from pathlib import Path
os.umask(0o077)
root=Path(tempfile.mkdtemp(prefix='v34b3-restore-',dir='/opt/agent-one-lab/rehearsals'));source=root/'source';source.mkdir()
with zipfile.ZipFile(io.BytesIO(base64.b64decode(ARCHIVE))) as archive:archive.extractall(source)
for p in [source,*source.rglob('*')]:p.chmod(0o755 if p.is_dir() else 0o644)
data=root/'data';data.mkdir();os.chown(data,10001,10001)
image=subprocess.check_output(['docker','inspect','--format','{{.Image}}','agentone-provider-lab-api-1'],text=True).strip()
report={'server_private_directory':str(root),'image':image,'passed':False}
try:
 with (root/'private.log').open('w') as log:
  subprocess.run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','160m','--pids-limit','32','--workdir','/candidate','--mount','type=bind,src='+str(source)+',dst=/candidate,readonly','--mount','type=bind,src='+str(data)+',dst=/data','-e','PROVIDER_DATA=/data',image,'python','-m','validation.v03_candidate_memory_restore'],stdout=log,stderr=subprocess.STDOUT,check=True,timeout=45)
 report.update(json.loads((data/'memory-restore-result.json').read_text()))
except Exception as error:report['error_type']=type(error).__name__
print(json.dumps(report))
'''
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=75)
if r.returncode:raise SystemExit('Restore rehearsal transport failed; no private logs exported')
report=json.loads(r.stdout);report['source_sha256']={str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
(root/'evidence/v03/v34b3-memory-restore.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2));raise SystemExit(not report['passed'])
