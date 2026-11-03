"""Ship public candidate source; run bounded browser proof without prod mounts."""
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

root=Path(__file__).resolve().parents[1]
names=['provider/__init__.py','provider/adapter.py','provider/browser_adapter.py','provider/browser_runtime.py','validation/v03_browser_candidate.py','deploy/v03/browser.apparmor','deploy/v03/browser-seccomp.json']
buffer=io.BytesIO()
with zipfile.ZipFile(buffer,'w') as archive:
    for name in names:archive.writestr(name,(root/name).read_bytes())
encoded=base64.b64encode(buffer.getvalue()).decode()
host=r'''
import base64,fcntl,io,json,os,secrets,subprocess,tempfile,urllib.request,zipfile
from pathlib import Path
def run(args,**kwargs):return subprocess.run(args,text=True,check=True,**kwargs)
report={'scope':'real offline Browser candidate only; no main Agent/model/production database or service change'}
execution='v33b1-'+secrets.token_hex(6)
directory=Path(tempfile.mkdtemp(prefix='agentone-v33b1-source-'));directory.chmod(0o755)
zipfile.ZipFile(io.BytesIO(base64.b64decode(ENCODED))).extractall(directory)
for folder,dirs,files in os.walk(directory):
 os.chmod(folder,0o755)
 for name in files:os.chmod(Path(folder)/name,0o644)
image=run(['docker','inspect','--format','{{.Image}}','agentone-provider-lab-api-1'],capture_output=True).stdout.strip()
gid=str(os.stat('/var/run/docker.sock').st_gid)
def health():
 with urllib.request.urlopen('http://127.0.0.1:18100/health',timeout=5) as response:return json.load(response)
def candidate(mode,suffix,receipt=None):
 cmd=['docker','run','--rm','--name',execution+'-controller-'+mode,'--network','none','--workdir','/candidate','--read-only','--user','10001:10001','--group-add',gid,'--cap-drop','ALL','--security-opt','no-new-privileges','--cpus','0.5','--memory','128m','--pids-limit','64','--tmpfs','/tmp:size=16m',
 '--mount','type=bind,src='+str(directory)+',dst=/candidate,readonly','--mount','type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,readonly','-e','PYTHONPATH=/candidate',image,'python','-m','validation.v03_browser_candidate',mode,execution+suffix]
 if receipt:cmd.append(json.dumps(receipt))
 result=subprocess.run(cmd,text=True,capture_output=True,timeout=90)
 if result.returncode:
  return {'passed':False,'candidate_exit_code':result.returncode,'candidate_diagnostic':result.stderr[-2400:]}
 return json.loads(result.stdout)
with open('/run/agentone-v03-rehearsal.lock','a') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 assert 'agentone-browser-v1 ' not in Path('/sys/kernel/security/apparmor/profiles').read_text(),'Candidate policy name already in use'
 report['before_health']=health()
 try:
  run(['apparmor_parser','-a',str(directory/'deploy/v03/browser.apparmor')],capture_output=True)
  report['candidate_apparmor_loaded']=True
  report['runtime']=candidate('validate','-normal')
  if report['runtime']['passed']:
   left=candidate('leave','-recovery')
   report['separate_process_recovery']=candidate('recover','-recovery',left['resource'])
   report['separate_process_recovery']['previous_process_exited_without_cleanup']=True
  report['passed']=report['runtime']['passed'] and all(report.get('separate_process_recovery',{}).get('cleanup',{}).values()) and bool(report.get('separate_process_recovery'))
 except Exception as error:
  report.update(passed=False,error=type(error).__name__)
 finally:
  # Cleanup only this unique candidate's browser labels, never existing leases.
  ids=[]
  for suffix in ['-normal','-recovery']:
   ids+=run(['docker','ps','-aq','--filter','label=agentone.execution='+execution+suffix],capture_output=True).stdout.split()
  if ids:run(['docker','rm','-f']+ids,capture_output=True)
  report['leftover_candidate_instances']=sum(len(run(['docker','ps','-aq','--filter','label=agentone.execution='+execution+s],capture_output=True).stdout.split()) for s in ['-normal','-recovery'])
  report['after_health']=health()
  report['production_worker_paused']=json.loads(run(['docker','inspect','--format','{{json .State}}','agentone-provider-lab-worker-1'],capture_output=True).stdout)['Paused']
  if report.get('candidate_apparmor_loaded'):
   run(['apparmor_parser','-R',str(directory/'deploy/v03/browser.apparmor')],capture_output=True)
  report['candidate_apparmor_unloaded']='agentone-browser-v1 ' not in Path('/sys/kernel/security/apparmor/profiles').read_text()
 report['passed']=bool(report.get('passed') and report['leftover_candidate_instances']==0 and report['candidate_apparmor_unloaded'] and not report['production_worker_paused'] and report['after_health']['status']=='ok' and report['before_health']['revision']==report['after_health']['revision'])
print(json.dumps(report))
'''.replace('ENCODED',repr(encoded))
compile(host,'<browser-proof-remote>','exec')
result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=host,capture_output=True,text=True,timeout=300)
if result.returncode:raise SystemExit('Browser candidate transport failed: '+str(result.returncode))
report=json.loads(result.stdout)
report['source_sha256']={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in names}
(root/'evidence/v03/v33b1-browser-rehearsal.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2))
raise SystemExit(not report.get('passed'))
