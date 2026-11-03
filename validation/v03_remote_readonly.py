"""Read-only candidate probes on the existing server, without service replacement."""
import base64
import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

parser = argparse.ArgumentParser()
parser.add_argument('--recovery', action='store_true', help='Save recovery evidence without replacing historical stage probes')
args = parser.parse_args()
root = Path(__file__).resolve().parents[1]
buffer = io.BytesIO()
sources = ['provider/__init__.py', 'provider/adapter.py', 'provider/cube.py', 'provider/vm.py',
           'provider/infra_configuration.py', 'vm_broker/__init__.py', 'vm_broker/manager.py', 'vm_broker/__main__.py']
with zipfile.ZipFile(buffer, 'w') as archive:
    for name in sources:
        archive.writestr(name, (root / name).read_bytes())
encoded = base64.b64encode(buffer.getvalue()).decode()
candidate = '''import base64,io,json,sys,tempfile,zipfile
with tempfile.TemporaryDirectory() as folder:
 zipfile.ZipFile(io.BytesIO(base64.b64decode(%r))).extractall(folder)
 sys.path.insert(0,folder)
 from provider.infra_configuration import LocalProbe
 print(json.dumps(LocalProbe(folder)(['container','microvm','vm'])))
''' % encoded
host = '''import base64,io,json,subprocess,sys,tempfile,threading,zipfile
from datetime import datetime,timezone
report={'observed_at':datetime.now(timezone.utc).isoformat(),'scope':'candidate read-only probes; no workload, grants or service replacement'}
image=subprocess.check_output(['docker','inspect','--format','{{.Image}}','agentone-provider-lab-api-1'],text=True).strip()
command=['docker','run','--rm','-i','--network','host','--read-only','--tmpfs','/tmp:rw,nosuid,nodev,size=32m','--mount','type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,readonly','--mount','type=bind,src=/run/agentone-vm,dst=/run/agentone-vm,readonly',image,'python','-']
p=subprocess.run(command,input=%r,capture_output=True,text=True,timeout=120)
report['probe_exit_code']=p.returncode
report['probes']=json.loads(p.stdout) if p.returncode==0 else {'error':'CANDIDATE_PROBE_FAILED'}
with tempfile.TemporaryDirectory(prefix='agentone-v03-readonly-') as folder:
 zipfile.ZipFile(io.BytesIO(base64.b64decode(%r))).extractall(folder)
 sys.path.insert(0,folder)
 try:
  from vm_broker.manager import Manager
  from vm_broker import __main__ as broker
  from provider.vm import VMAdapter
  broker.manager=Manager()
  server=broker.Server(folder+'/candidate.sock',broker.Handler)
  thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
  try:
   report['candidate_vm_broker_capabilities']=VMAdapter(folder+'/candidate.sock').request('capabilities')
   report['candidate_vm_broker_managed_instances']=len(VMAdapter(folder+'/candidate.sock').list_managed())
  finally:server.shutdown();server.server_close();thread.join(3)
 except Exception as e:report['candidate_vm_host_capabilities']={'error':type(e).__name__}
report['services']={name:subprocess.run(['systemctl','is-active',name],capture_output=True,text=True).stdout.strip() for name in ['agentone-console-lab','agentone-provider-lab','agentone-vm-broker']}
print(json.dumps(report))
''' % (candidate, encoded)
result = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', 'root@192.168.12.215', 'python3 -'], input=host, capture_output=True, text=True, timeout=180)
if result.returncode:
    raise SystemExit('Read-only probe transport failed: ' + str(result.returncode))
report = json.loads(result.stdout)
report['source_sha256'] = {name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in sources}
target = root / ('evidence/v03/v33-recovery-readonly-probes.json' if args.recovery else 'evidence/v03/v31b-readonly-probes.json')
target.write_text(json.dumps(report, indent=2) + '\n')
print(json.dumps(report, indent=2))
