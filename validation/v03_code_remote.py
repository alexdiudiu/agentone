"""Isolated runtime-only candidate with maintenance lock and original Worker restore."""
import base64,hashlib,io,json,subprocess,zipfile
from pathlib import Path
root=Path(__file__).resolve().parents[1]
names=['provider/__init__.py','provider/adapter.py','provider/code_adapter.py','provider/code_runtime.py','validation/v03_code_candidate.py']
sources={name:(root/name).read_bytes() for name in names}
buffer=io.BytesIO()
with zipfile.ZipFile(buffer,'w') as archive:
    for name,data in sources.items():archive.writestr(name,data)
host=r'''
import base64,fcntl,io,json,os,secrets,sqlite3,subprocess,tempfile,urllib.request,zipfile
from pathlib import Path

def run(args,**kwargs):return subprocess.run(args,text=True,check=True,timeout=40,**kwargs)
def health():
 with urllib.request.urlopen('http://127.0.0.1:18100/health',timeout=5) as response:return json.load(response)
execution='v33c1-'+secrets.token_hex(6)
directory=Path(tempfile.mkdtemp(prefix='agentone-v33c1-source-'));directory.chmod(0o755)
zipfile.ZipFile(io.BytesIO(base64.b64decode(ARCHIVE))).extractall(directory)
for folder,dirs,files in os.walk(directory):
 os.chmod(folder,0o755)
 for name in files:os.chmod(Path(folder)/name,0o644)
proof=Path(tempfile.mkdtemp(prefix='agentone-v33c1-private-'));os.chown(proof,10001,10001);proof.chmod(0o700)
image=run(['docker','inspect','--format','{{.Image}}','agentone-provider-lab-api-1'],capture_output=True).stdout.strip()
gid=str(os.stat('/var/run/docker.sock').st_gid)
worker='agentone-provider-lab-worker-1'
report={'scope':'real offline code adapter only; no main Agent/ledger/model/MCP integration; no production deployment','cases':{},'server_private_directory':str(proof)}

def candidate(mode,receipt=None):
 cmd=['docker','run','--rm','--name',execution+'-controller-'+mode,'--network','none','--workdir','/candidate','--read-only','--user','10001:10001','--group-add',gid,'--cap-drop','ALL','--security-opt','no-new-privileges','--cpus','0.5','--memory','128m','--pids-limit','64','--tmpfs','/tmp:size=16m',
 '--mount','type=bind,src='+str(directory)+',dst=/candidate,readonly','--mount','type=bind,src='+str(proof)+',dst=/proof','--mount','type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,readonly','-e','PYTHONPATH=/candidate',image,'python','-m','validation.v03_code_candidate',mode,execution+('-leave' if mode=='recover' else '-'+mode)]
 if receipt:cmd.append(json.dumps(receipt))
 result=subprocess.run(cmd,text=True,capture_output=True,timeout=75)
 if result.returncode:
  diagnostic=proof/(mode+'-diagnostic.log');diagnostic.write_text(result.stderr[-16000:]);diagnostic.chmod(0o600)
  return {'passed':False,'candidate_exit_code':result.returncode,'error':'candidate failed; private diagnostics retained on server'}
 return json.loads(result.stdout)

def idle():
 with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
  return con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0 and con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0

with open('/run/agentone-v03-rehearsal.lock','a') as lock:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
 report['before_health']=health()
 state=json.loads(run(['docker','inspect','--format','{{json .State}}',worker],capture_output=True).stdout)
 assert state['Running'] and not state['Paused'] and idle(),'Original Worker not idle/unpaused'
 run(['docker','pause',worker],capture_output=True)
 try:
  assert idle(),'Execution appeared before maintenance pause'
  for mode in ['normal','truncated','timeout','cancel']:
   report['cases'][mode]=candidate(mode)
   if not report['cases'][mode].get('passed'):break
  if all(x.get('passed') for x in report['cases'].values()):
   left=candidate('leave')
   if 'resource' in left:
    report['separate_process_recovery']=candidate('recover',left['resource'])
    report['separate_process_recovery']['previous_process_exited_without_cleanup']=True
 except Exception as error:report['error_type']=type(error).__name__
 finally:
  # Only remove this unpredictable candidate's labeled code instances/controllers.
  for mode in ['normal','truncated','timeout','cancel','leave']:
   refs=run(['docker','ps','-aq','--filter','label=agentone.execution='+execution+'-'+mode],capture_output=True).stdout.split()
   if refs:run(['docker','rm','-f']+refs,capture_output=True)
  for mode in ['normal','truncated','timeout','cancel','leave','recover']:
   ref=execution+'-controller-'+mode
   if subprocess.run(['docker','inspect',ref],capture_output=True).returncode==0:run(['docker','rm','-f',ref],capture_output=True)
  report['leftover_candidate_instances']=sum(len(run(['docker','ps','-aq','--filter','label=agentone.execution='+execution+'-'+mode],capture_output=True).stdout.split()) for mode in ['normal','truncated','timeout','cancel','leave'])
  if report['leftover_candidate_instances']==0:run(['docker','unpause',worker],capture_output=True)
  report['production_worker_resumed']=not json.loads(run(['docker','inspect','--format','{{json .State}}',worker],capture_output=True).stdout)['Paused']
  report['after_health']=health()
  report['passed']=bool(len(report['cases'])==4 and all(x.get('passed') for x in report['cases'].values()) and all(report.get('separate_process_recovery',{}).get('cleanup',{'absent':False}).values()) and report['leftover_candidate_instances']==0 and report['production_worker_resumed'] and report['after_health']['status']=='ok' and report['before_health']['revision']==report['after_health']['revision'])
print(json.dumps(report))
'''.replace('ARCHIVE',repr(base64.b64encode(buffer.getvalue()).decode()))
compile(host,'<code-remote>','exec')
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=host,capture_output=True,text=True,timeout=360)
if r.returncode:raise SystemExit('Code candidate transport failed: '+str(r.returncode))
report=json.loads(r.stdout);report['source_sha256']={name:hashlib.sha256(data).hexdigest() for name,data in sources.items()}
(root/'evidence/v03/v33c1-code-rehearsal.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2));raise SystemExit(not report.get('passed'))
