"""Reviewable frozen candidate: prepare locally, execute only the recorded archive."""
import argparse,base64,hashlib,io,json,subprocess,zipfile
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
MANIFEST=ROOT/'evidence/v04/v46-candidate-package.json'

def prepare():
    files=[p for directory in ['provider','vm_broker','runtime-compat','examples/standard_loop'] for p in (ROOT/directory).rglob('*')
           if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(ROOT) and p.suffix in {'.py','.json','.lock'}]
    files += [ROOT/p for p in ['validation/v04_candidate_resources.py','validation/v04_resources_rehearse.py','validation/v03_candidate_migration.py']]
    archive=io.BytesIO();hashes={}
    with zipfile.ZipFile(archive,'w',compression=zipfile.ZIP_DEFLATED) as z:
        for path in sorted(set(files)):
            name=str(path.relative_to(ROOT));raw=path.read_bytes();info=zipfile.ZipInfo(name,(1980,1,1,0,0,0));info.compress_type=zipfile.ZIP_DEFLATED;info.external_attr=0o100640<<16
            z.writestr(info,raw);hashes[name]=hashlib.sha256(raw).hexdigest()
    raw=archive.getvalue();digest=hashlib.sha256(raw).hexdigest();target=ROOT/'build'/('agentone-v04-resources-'+digest[:12]+'.zip');target.parent.mkdir(exist_ok=True);target.write_bytes(raw)
    report={'destination':'root@192.168.12.215','archive':str(target),'archive_sha256':digest,'bytes':len(raw),'files':len(hashes),'source_sha256':hashes,
            'scope':'isolated schema18-to-22 copy and one real VM/Skills/knowledge/business-MCP/Memory task; maximum six existing-connection model calls with synthetic data',
            'production_cutover':False,'production_database_write':False,'production_worker_pause':'only after idle verification; resume after verified resource cleanup',
            'credentials':'existing model configuration mounted read-only on server only; never sent to local machine','status':'PREPARED_NOT_EXECUTED'}
    MANIFEST.write_text(json.dumps(report,indent=2)+'\n');return report

def execute():
    package=json.loads(MANIFEST.read_text());raw=Path(package['archive']).read_bytes()
    assert hashlib.sha256(raw).hexdigest()==package['archive_sha256'],'Frozen archive changed'
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        assert set(z.namelist())==set(package['source_sha256'])
        for name,sha in package['source_sha256'].items():assert hashlib.sha256(z.read(name)).hexdigest()==sha
    script='''import base64,io,os,runpy,sys,tempfile,zipfile
os.umask(0o077)
folder=tempfile.mkdtemp(prefix='agentone-v04-resources-')
with zipfile.ZipFile(io.BytesIO(base64.b64decode(%r))) as archive:
 for name in archive.namelist():
  assert not name.startswith('/') and '..' not in name.split('/')
 archive.extractall(folder)
for directory,names,files in os.walk(folder):
 os.chown(directory,0,10001);os.chmod(directory,0o750)
 for name in files:
  os.chown(os.path.join(directory,name),0,10001);os.chmod(os.path.join(directory,name),0o640)
sys.path.insert(0,folder)
runpy.run_path(folder+'/validation/v04_resources_rehearse.py',run_name='__main__')
'''%base64.b64encode(raw).decode()
    r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8',package['destination'],'python3 -'],input=script,capture_output=True,text=True,timeout=2100)
    if not r.stdout.strip():raise SystemExit('Candidate transport failed; diagnostics remain server-private')
    report=json.loads(r.stdout);report['source_sha256']=package['source_sha256'];report['archive_sha256']=package['archive_sha256']
    (ROOT/'evidence/v04/v46-runtime.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2));raise SystemExit(not report.get('passed'))

def main():
    parser=argparse.ArgumentParser();group=parser.add_mutually_exclusive_group();group.add_argument('--prepare-only',action='store_true');group.add_argument('--execute',action='store_true');args=parser.parse_args()
    if args.execute:execute()
    else:
        report=prepare();print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2))

if __name__=='__main__':main()
