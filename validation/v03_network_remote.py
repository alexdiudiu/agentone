"""Isolated network rehearsal; no credentials, DB copies, models or deployment."""
import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

root = Path(__file__).resolve().parents[1]
names = ['provider/__init__.py','provider/adapter.py','provider/browser_network.py',
         'provider/browser_egress.py','validation/v03_candidate_network.py']
buffer = io.BytesIO()
with zipfile.ZipFile(buffer,'w') as archive:
    for name in names:archive.writestr(name,(root/name).read_bytes())
encoded = base64.b64encode(buffer.getvalue()).decode()
bootstrap = '''import base64,io,runpy,sys,tempfile,zipfile
with tempfile.TemporaryDirectory() as folder:
 zipfile.ZipFile(io.BytesIO(base64.b64decode(%r))).extractall(folder)
 sys.path.insert(0,folder)
 runpy.run_path(folder+'/validation/v03_candidate_network.py',run_name='__main__')
''' % encoded
host = r'''
import fcntl,json,os,secrets,sqlite3,subprocess,time
from pathlib import Path
os.umask(0o077)
def run(args,**kwargs):return subprocess.run(args,check=True,capture_output=True,text=True,**kwargs)
def idle():
 with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
  if con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0] or con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]:raise RuntimeError('Production not idle')
worker='agentone-provider-lab-worker-1'
report={'scope':'fixed isolated network/CONNECT candidate; no Browser or models','passed':False}
with open('/run/agentone-v03-rehearsal.lock','w') as lock,open('/run/agentone-v02-rehearsal.lock','a') as legacy:
 fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(legacy,fcntl.LOCK_EX|fcntl.LOCK_NB)
 idle()
 state=json.loads(run(['docker','inspect',worker]).stdout)[0]
 if not state['State']['Running'] or state['State']['Paused']:raise RuntimeError('Worker unavailable')
 image=state['Image']
 folder=Path('/opt/agent-one-lab/rehearsals')/('v33-network-'+time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3));folder.mkdir(mode=0o700)
 report['server_private_directory']=str(folder)
 name=folder.name+'-controller';paused=False;clean=False
 try:
  run(['docker','pause',worker]);paused=True;idle()
  result=run(['docker','run','--rm','-i','--name',name,'--network','host','--read-only','--user','10001:10001','--group-add',str(os.stat('/var/run/docker.sock').st_gid),'--cap-drop','ALL','--security-opt','no-new-privileges:true','--memory','192m','--cpus','0.5','--pids-limit','96','--tmpfs','/tmp:rw,nosuid,nodev,size=32m','--mount','type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock',image,'python','-'],input=BOOTSTRAP,timeout=180)
  report['network']=json.loads(result.stdout)
  clean=bool(report['network'].get('cleanup_confirmed'))
  report['passed']=report['network'].get('passed') is True and clean
 except Exception as error:
  report['error_type']=type(error).__name__
  # Private diagnostics only. Do not emit fixed-program exception output.
  (folder/'failure.log').write_text(getattr(error,'stderr','') or type(error).__name__)
 finally:
  # Kill a stuck controller, but never treat this as proof its child creates settled.
  remaining=subprocess.run(['docker','inspect',name],capture_output=True)
  if remaining.returncode==0:
   subprocess.run(['docker','rm','-f',name],capture_output=True);clean=False
  report['cleanup_confirmed']=clean
  if paused and clean:run(['docker','unpause',worker])
  report['production_worker_resumed']=paused and clean
  report['worker_paused_after']=json.loads(run(['docker','inspect','--format','{{json .State}}',worker]).stdout)['Paused']
  (folder/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report))
'''.replace('BOOTSTRAP',repr(bootstrap))
compile(host,'<network-host>','exec')
result = subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],
                        input=host,capture_output=True,text=True,timeout=240)
if result.returncode:raise SystemExit('Network orchestration failed; inspect server-local diagnostics')
report = json.loads(result.stdout)
report['source_sha256'] = {name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in names}
(root/'evidence/v03/v33b2b2a-network-rehearsal.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
raise SystemExit(not report.get('passed'))
