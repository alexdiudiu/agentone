"""Freeze candidate source; transport only source and sanitized summaries."""
import base64,hashlib,io,json,subprocess,zipfile
from pathlib import Path
root=Path(__file__).resolve().parents[1]
files=[p for directory in ['provider','vm_broker','runtime-compat','examples/standard_loop'] for p in (root/directory).rglob('*') if p.is_file() and p.suffix in {'.py','.json','.lock'}]
files += [root/p for p in ['validation/v04_candidate_endpoints.py','validation/v04_endpoints_rehearse.py','validation/v03_candidate_migration.py']]
archive=io.BytesIO();hashes={}
with zipfile.ZipFile(archive,'w') as z:
    for path in files:
        name=str(path.relative_to(root));raw=path.read_bytes();z.writestr(name,raw);hashes[name]=hashlib.sha256(raw).hexdigest()
raw=archive.getvalue();encoded=base64.b64encode(raw).decode()
script='''import base64,io,os,runpy,sys,tempfile,zipfile
os.umask(0o077)
folder=tempfile.mkdtemp(prefix='agentone-v04-endpoints-')
zipfile.ZipFile(io.BytesIO(base64.b64decode(%r))).extractall(folder)
for directory,names,files in os.walk(folder):
 os.chmod(directory,0o755)
 for name in files:os.chmod(os.path.join(directory,name),0o644)
sys.path.insert(0,folder)
runpy.run_path(folder+'/validation/v04_endpoints_rehearse.py',run_name='__main__')
'''%encoded
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=2100)
if r.returncode:raise SystemExit('Candidate orchestration failed; diagnostics remain server-private')
report=json.loads(r.stdout);report['source_sha256']=hashes;report['archive_sha256']=hashlib.sha256(raw).hexdigest()
(root/'evidence/v04/v42c-runtime.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2));raise SystemExit(not report['passed'])
