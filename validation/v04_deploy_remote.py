"""Transfer the frozen reviewed release source and perform an authorized candidate cutover."""
import argparse,base64,hashlib,io,json,subprocess,tarfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--execute',action='store_true');parser.add_argument('--candidate-with-pending-browser',action='store_true');parser.add_argument('--grant-author-resources',action='store_true');args=parser.parse_args()
    package=json.loads((ROOT/'evidence/v04/v46-release-package.json').read_text());raw=Path(package['archive']).read_bytes();assert hashlib.sha256(raw).hexdigest()==package['archive_sha256']
    with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as archive:
        assert {m.name for m in archive.getmembers()}==set(package['source_sha256'])|{'RELEASE.json'}
        for member in archive.getmembers():
            assert member.isfile() and not member.name.startswith('/') and '..' not in Path(member.name).parts
            if member.name!='RELEASE.json':assert hashlib.sha256(archive.extractfile(member).read()).hexdigest()==package['source_sha256'][member.name]
        embedded=json.loads(archive.extractfile('RELEASE.json').read());assert embedded['source_revision']==package['source_revision'] and embedded['source_sha256']==package['source_sha256']
    if not args.execute:
        print(json.dumps({'verified':True,'status':'NOT_DEPLOYED','destination':'root@192.168.12.215','version':package['product_version'],'files':package['files'],'archive_sha256':package['archive_sha256'],'browser_gate':'pending'},indent=2));return
    if not args.candidate_with_pending_browser:parser.error('Pending browser validation requires explicit candidate mode')
    options=['--source','SOURCE','--candidate-with-pending-browser']+(['--grant-author-resources'] if args.grant_author_resources else [])
    script='ARCHIVE='+repr(base64.b64encode(raw).decode())+'\nDIGEST='+repr(package['archive_sha256'])+'\nREVISION='+repr(package['source_revision'])+'\nOPTIONS='+repr(options)+'\n'+'''
import base64,contextlib,hashlib,io,json,os,runpy,sys,tarfile,traceback
from pathlib import Path
os.umask(0o077)
source=Path('/opt/agent-one-lab/releases/v04-sources')/REVISION
source.parent.mkdir(parents=True,exist_ok=True,mode=0o700);source.mkdir(mode=0o700,exist_ok=False)
raw=base64.b64decode(ARCHIVE);assert hashlib.sha256(raw).hexdigest()==DIGEST
with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as archive:
 for member in archive.getmembers():assert member.isfile() and not member.name.startswith('/') and '..' not in Path(member.name).parts
 archive.extractall(source)
sys.path.insert(0,str(source));sys.argv=['cutover.py']+[str(source) if value=='SOURCE' else value for value in OPTIONS]
try:
 with (source/'private-orchestration.log').open('w') as log,contextlib.redirect_stderr(log):runpy.run_path(str(source/'deploy/v04/cutover.py'),run_name='__main__')
except SystemExit:raise
except BaseException as error:
 print(json.dumps({'complete':False,'source_directory':str(source),'error_type':type(error).__name__,'error_frames':[{'file':Path(f.filename).name,'line':f.lineno} for f in traceback.extract_tb(error.__traceback__)[-4:]],'diagnostics':'server-private orchestration log; inspect current service state before any retry'}));raise SystemExit(1)
'''
    result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=1200)
    if not result.stdout.strip():raise SystemExit('Deployment transport outcome unknown; inspect server state before retry; private logs not exported')
    report=json.loads(result.stdout);report.update(archive_sha256=package['archive_sha256'],source_revision=package['source_revision'])
    (ROOT/'evidence/v04/v46-deployment.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2));raise SystemExit(not report.get('complete'))

if __name__=='__main__':main()
