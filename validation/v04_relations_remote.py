"""Copy projection source only, read the explicit prior candidate DB without credentials."""
import base64,hashlib,io,json,subprocess,zipfile
from pathlib import Path
root=Path(__file__).resolve().parents[1];previous=json.loads((root/'evidence/v04/v42c-runtime.json').read_text());assert previous['passed']
folder=previous['server_private_directory'];image=previous['dependency_image_id']
files=[p for p in (root/'provider').glob('*') if p.is_file() and p.suffix in {'.py','.json','.lock'}]+[root/'validation/v04_candidate_relations.py']
buffer=io.BytesIO();hashes={}
with zipfile.ZipFile(buffer,'w') as z:
    for p in files:
        name=str(p.relative_to(root));raw=p.read_bytes();z.writestr(name,raw);hashes[name]=hashlib.sha256(raw).hexdigest()
encoded=base64.b64encode(buffer.getvalue()).decode()
script='''import base64,hashlib,io,json,os,sqlite3,subprocess,tempfile,zipfile
from pathlib import Path
os.umask(0o077);source=Path(tempfile.mkdtemp(prefix='agentone-v43-relations-'))
zipfile.ZipFile(io.BytesIO(base64.b64decode(%r))).extractall(source)
for directory,names,files in os.walk(source):
 os.chmod(directory,0o755)
 for name in files:os.chmod(os.path.join(directory,name),0o644)
source_db=Path(%r)/'data/provider.sqlite3'
original_file_hash=hashlib.sha256(source_db.read_bytes()).hexdigest()
data=Path(tempfile.mkdtemp(prefix='agentone-v43-projection-data-'))
with sqlite3.connect('file:'+str(source_db)+'?mode=ro',uri=True) as original,sqlite3.connect(data/'provider.sqlite3') as copy:
 original_logical_hash=hashlib.sha256('\\n'.join(original.iterdump()).encode()).hexdigest()
 original.backup(copy)
 copy.execute('PRAGMA journal_mode=DELETE')
os.chown(data,10001,10001);os.chmod(data,0o700)
os.chown(data/'provider.sqlite3',10001,10001);os.chmod(data/'provider.sqlite3',0o600)
args=['docker','run','--rm','--network','none','--read-only','--workdir','/candidate','--user','10001:10001','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','256m','--cpus','1','--pids-limit','64','-e','PYTHONPATH=/candidate','--mount','type=bind,src='+str(source)+',dst=/candidate,readonly','--mount','type=bind,src='+str(data)+',dst=/data,readonly',%r,'python','-B','-m','validation.v04_candidate_relations']
r=subprocess.run(args,capture_output=True,text=True,timeout=90)
if r.returncode:
 (source_db.parent.parent/'relations-projection.log').write_text(r.stderr)
 raise SystemExit('Read-only projection failed; private diagnostics not exported')
report=json.loads(r.stdout)
report['normalized_snapshot_matches_source']=report['database_logical_sha256']==original_logical_hash
report['original_database_file_unchanged']=hashlib.sha256(source_db.read_bytes()).hexdigest()==original_file_hash
assert report['normalized_snapshot_matches_source'] and report['original_database_file_unchanged']
print(json.dumps(report))
'''%(encoded,folder,image)
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=120)
if r.returncode:raise SystemExit('Read-only projection orchestration failed')
report=json.loads(r.stdout);report['source_sha256']=hashes
(root/'evidence/v04/v43a-real-ledger-projection.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2));raise SystemExit(not report['passed'])
