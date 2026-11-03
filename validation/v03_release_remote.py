"""Transfer only the frozen source archive, keep backups/config/logs on the server."""
import base64,json,subprocess
from pathlib import Path
root=Path(__file__).resolve().parents[1];manifest=json.loads((root/'evidence/v03/v03-release-package.json').read_text())
assert json.loads((root/'evidence/v03/v34c-tests.json').read_text())['passed']
for evidence in ['v36-final-rehearsal.json','v33-combined-fault-rehearsal.json','v36-byo-memory-rehearsal.json','v34b3-memory-restore.json']:
    assert json.loads((root/'evidence/v03'/evidence).read_text())['passed'],evidence
archive=Path(manifest['archive']);encoded=base64.b64encode(archive.read_bytes()).decode()
script='ARCHIVE_BYTES='+repr(encoded)+'\nARCHIVE_HASH='+repr(manifest['archive_sha256'])+'\nSOURCE_REVISION='+repr(manifest['source_revision'])+'\n'+r'''
import base64,hashlib,io,json,os,tarfile,runpy,sys
from pathlib import Path
os.umask(0o077)
raw=base64.b64decode(ARCHIVE_BYTES);assert hashlib.sha256(raw).hexdigest()==ARCHIVE_HASH
source=Path('/opt/agent-one-lab/releases/stage-sources')/SOURCE_REVISION
source.parent.mkdir(parents=True,exist_ok=True);source.mkdir(mode=0o700,exist_ok=False)
with tarfile.open(fileobj=io.BytesIO(raw),mode='r:gz') as archive:
 for member in archive.getmembers():assert member.isfile() and not member.name.startswith('/') and '..' not in Path(member.name).parts
 archive.extractall(source)
sys.argv=['release_cutover.py','--source',str(source)]
runpy.run_path(str(source/'deploy/v03/release_cutover.py'),run_name='__main__')
'''
compile(script,'<stage-transfer>','exec')
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=1800)
try:report=json.loads(r.stdout)
except json.JSONDecodeError:raise SystemExit('Stage deployment transport/orchestration failed; inspect server state; no private logs exported')
(root/'evidence/v03/v03-release-deployment.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2));raise SystemExit(not report.get('complete'))
