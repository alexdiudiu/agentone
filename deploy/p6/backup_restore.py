"""Quiescent private backup + isolated API/Worker restore rehearsal on existing runtime host.
No restore destination may be the live data directory. No private content is printed.
"""
import base64,hashlib,json,os,shutil,sqlite3,subprocess,tarfile,time,urllib.error,urllib.request
from pathlib import Path
ROOT=Path('/opt/agent-one-lab');PRIVATE=Path('/etc/agent-one-lab');LIVE=Path('/var/lib/agent-one-lab');units=['agentone-console-lab.service','agentone-provider-lab.service'];state=json.loads((PRIVATE/'p6-operator.json').read_text());BACKUP=ROOT/'backups/p6-full';RECOVERY=ROOT/'recovery/p6-drill';API='agentone-p6-restore-api';WORKER='agentone-p6-restore-worker';started=time.monotonic();report={};worker_started=False
os.umask(0o077)

def run(args,**kw):return subprocess.run(args,check=True,**kw)
def digest(p):
 with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def con(path):
 c=sqlite3.connect(path);c.row_factory=sqlite3.Row;return c
def idle():
 c=con(LIVE/'provider.sqlite3')
 assert c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
 assert c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0;c.close()
def owned_container_absent(name):
 r=subprocess.run(['docker','inspect',name],capture_output=True)
 assert r.returncode!=0,('Existing recovery container; inspect before reuse',name)
def logical(c):
 tables=[x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
 return {table:hashlib.sha256(json.dumps([list(x) for x in c.execute('SELECT * FROM '+table+' ORDER BY rowid')],ensure_ascii=False,separators=(',',':')).encode()).hexdigest() for table in tables}
def restore_query(script):
 return json.loads(subprocess.check_output(['docker','exec',API,'python','-c',script],text=True))

def api_probe():
 code="""import json,urllib.request,base64,hashlib
users=json.load(open('/run/secrets/users.json'));pub=PUB
h={'Authorization':'Bearer '+users['p6-check']['token']}
def get(path):
 with urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:18100'+path,headers=h)) as r:return json.load(r)
p=get('/agentone/v1/publications/'+pub);e=p['executions'][0]['id'];d=get('/api/v1/executions/'+e);a=next(x for x in get('/api/v1/executions/'+e+'/artifacts') if x['name']=='result.json');r=get('/api/v1/artifacts/'+a['id']+'/download')['result'];assert r['runs']==1 and r['statistics']['numeric']['amount']['sum']=='400'
assert hashlib.sha256(base64.b64decode(p['workspace']['files']['report.md'])).hexdigest()==r['report_sha256']
print(json.dumps({'authenticated_api':True,'historical_result_download':True,'restored_runs':r['runs'],'workspace_revision':p['workspace']['revision'],'report_sha256':r['report_sha256']}))""".replace('PUB',repr(state['publication']['id']))
 return restore_query(code)

idle();owned_container_absent(API);owned_container_absent(WORKER)
for unit in units:run(['systemctl','stop',unit])
try:
 idle()
 if not (BACKUP/'COMPLETE').exists():
  assert not BACKUP.exists(), 'Partial backup exists; inspect before resuming'
  BACKUP.mkdir(mode=0o700,parents=True);(BACKUP/'data').mkdir()
  src=sqlite3.connect(LIVE/'provider.sqlite3');dst=sqlite3.connect(BACKUP/'data/provider.sqlite3');src.backup(dst);dst.close();src.close()
  shutil.copytree(LIVE/'artifacts',BACKUP/'data/artifacts')
  shutil.copytree(PRIVATE,BACKUP/'private')
  for src in [PRIVATE,*PRIVATE.rglob('*')]:
   dst=BACKUP/'private'/src.relative_to(PRIVATE);info=src.stat();os.chown(dst,info.st_uid,info.st_gid)
  shutil.copytree(ROOT/'dependencies',BACKUP/'dependencies')
  shutil.copytree('/var/lib/libvirt/images/agentone/base',BACKUP/'vm-base')
  shutil.copytree(ROOT/'deploy/p6',BACKUP/'operations',ignore=shutil.ignore_patterns('__pycache__'))
  (BACKUP/'deployment').mkdir()
  for source,name in [(ROOT/'deploy/p1/.env','provider.env'),(ROOT/'deploy/p1/compose.yaml','provider-compose.yaml'),(ROOT/'deploy/p5a1/compose.yaml','console-compose.yaml')]:shutil.copy2(source,BACKUP/'deployment'/name)
  for name in ['agentone-provider-lab.service','agentone-console-lab.service','agentone-vm-broker.service']:shutil.copy2(Path('/etc/systemd/system')/name,BACKUP/'deployment'/name)
  release=json.loads((ROOT/'deploy/p5b/RELEASE.json').read_text());archive=ROOT/'releases'/release['source_archive']['filename'];shutil.copy2(archive,BACKUP/'source.tar.gz');shutil.copy2(ROOT/'deploy/p5b/RELEASE.json',BACKUP/'source.release.json')
  from_names=[release['images']['api']['tag'],release['images']['console']['tag']]
  # Include the pinned guest container image used by deterministic and stdlib BYO tasks.
  image_text=(ROOT/'provider/adapter.py').read_text();import re
  guest=re.search(r'^IMAGE = ["\']([^"\']+)',image_text,re.M).group(1);guest_id=subprocess.check_output(['docker','image','inspect',guest,'--format','{{.Id}}'],text=True).strip();from_names.append(guest_id)
  run(['docker','save','-o',str(BACKUP/'images.tar'),*from_names],stdout=subprocess.DEVNULL)
  for p in (BACKUP/'data').rglob('*'):
   os.chown(p,10001,10001)
  os.chown(BACKUP/'data',10001,10001)
  # Generated DB and all data are private, while container UID retains access.
  (BACKUP/'data/provider.sqlite3').chmod(0o600)
  catalog={str(p.relative_to(BACKUP)):digest(p) for p in sorted(BACKUP.rglob('*')) if p.is_file()}
  (BACKUP/'manifest.json').write_text(json.dumps({'files':catalog,'images':from_names,'guest_original_reference':guest,'guest_image_id':guest_id,'schema':6,'created_utc':time.strftime('%Y-%m-%dT%H:%M:%SZ',time.gmtime())},indent=2));(BACKUP/'COMPLETE').write_text('complete\n')
 print('BACKUP COMPLETE',flush=True)
 manifest=json.loads((BACKUP/'manifest.json').read_text())
 for name,sha in manifest['files'].items():assert digest(BACKUP/name)==sha,('Backup checksum',name)
 assert not RECOVERY.exists(),'Recovery destination already exists; inspect retained drill before another run'
 shutil.copytree(BACKUP,RECOVERY,copy_function=shutil.copy2)
 for src in [BACKUP,*BACKUP.rglob('*')]:
  dst=RECOVERY/src.relative_to(BACKUP);info=src.stat();os.chown(dst,info.st_uid,info.st_gid)
 for name,sha in manifest['files'].items():assert digest(RECOVERY/name)==sha,('Restore checksum',name)
 for p in (RECOVERY/'data').rglob('*'):os.chown(p,10001,10001)
 os.chown(RECOVERY/'data',10001,10001)
 before=con(BACKUP/'data/provider.sqlite3');restored=con(RECOVERY/'data/provider.sqlite3');assert before.execute('PRAGMA quick_check').fetchone()[0]=='ok' and restored.execute('PRAGMA quick_check').fetchone()[0]=='ok';assert logical(before)==logical(restored);table_count=len(logical(before));before.close();restored.close()
 with open(RECOVERY/'docker-load.log','w') as log:run(['docker','load','-i',str(RECOVERY/'images.tar')],stdout=log,stderr=subprocess.STDOUT)
 image=manifest['images'][0]
 # Restore API cannot contact host services or create sandboxes. All HTTP runs via docker exec.
 run(['docker','run','-d','--name',API,'--network','none','--read-only','--user','10001:10001','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','256m','--cpus','0.5','--pids-limit','64','--tmpfs','/tmp:size=16m','-v',str(RECOVERY/'data')+':/data','-v',str(RECOVERY/'private/users.json')+':/run/secrets/users.json:ro',image],stdout=subprocess.DEVNULL)
 probe=None
 for _ in range(20):
  try:probe=api_probe();break
  except subprocess.CalledProcessError:time.sleep(1)
 assert probe is not None
 print('RESTORED API VERIFIED',flush=True)
 # Submit one new operation to the restored API, reusing the restored owner/bindings/snapshot.
 submit="""import json,urllib.request
u=json.load(open('/run/secrets/users.json'));h={'Authorization':'Bearer '+u['p6-check']['token'],'Content-Type':'application/json','Idempotency-Key':'p6-restored-business'}
body={'expected_workspace_revision':2,'input':{'question':'请使用统计工具生成简短中文报告，并读取上次记录。'}}
r=urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:18100/agentone/v1/publications/PUB/executions',data=json.dumps(body).encode(),headers=h));print(json.dumps({'id':json.load(r)['id']}))""".replace('PUB',state['publication']['id'])
 eid=restore_query(submit)['id']
 gid=subprocess.check_output(['stat','-c','%g','/var/run/docker.sock'],text=True).strip()
 run(['docker','run','-d','--name',WORKER,'--network','host','--read-only','--user','10001:10001','--group-add',gid,'--cap-drop','ALL','--security-opt','no-new-privileges','--memory','256m','--cpus','1.0','--pids-limit','64','--tmpfs','/tmp:size=16m','-v',str(RECOVERY/'data')+':/data','-v',str(RECOVERY/'dependencies')+':/opt/agent-one-dependencies:ro','-v',str(RECOVERY/'private/model.json')+':/run/secrets/model.json:ro','-v',str(RECOVERY/'private/container-trust')+':/run/container-trust:ro','-v','/var/run/docker.sock:/var/run/docker.sock','-v','/run/agentone-vm:/run/agentone-vm:ro',image,'python','-m','provider.worker'],stdout=subprocess.DEVNULL)
 worker_started=True
 for _ in range(300):
  c=con(RECOVERY/'data/provider.sqlite3');e=c.execute('SELECT state,error FROM infra_executions WHERE id=?',(eid,)).fetchone();active=c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0];c.close()
  if e['state'] in ('SUCCEEDED','FAILED','CANCELED') and active==0:break
  time.sleep(.5)
 assert e['state']=='SUCCEEDED' and active==0,(e['state'],e['error'])
 c=con(RECOVERY/'data/provider.sqlite3');path=c.execute("SELECT path FROM artifacts WHERE execution_id=? AND name='result.json'",(eid,)).fetchone()[0];r=json.loads((RECOVERY/'data'/path).read_text())['result'];assert r['runs']==2 and r['previous_workspace_runs']==1 and r['previous_memory']['runs']==1 and r['statistics']['numeric']['amount']['sum']=='400'
 prod=con(LIVE/'provider.sqlite3');live_ws=prod.execute('SELECT revision FROM agent_workspaces WHERE id=?',(state['publication']['workspace_id'],)).fetchone()[0];assert live_ws==2;prod.close();c.close()
 report={'passed':True,'backup_directory':str(BACKUP),'recovery_directory':str(RECOVERY),'files_verified':len(manifest['files']),'logical_tables_equal_before_execution':table_count,'sqlite_quick_check':'ok','offline_docker_load':'passed','restored_api':probe,'restored_execution_id':eid,'restored_runs':2,'restored_previous_workspace_runs':1,'restored_previous_memory_runs':1,'production_workspace_revision_unchanged':2,'resources_released':True,'rpo_snapshot_utc':manifest['created_utc'],'elapsed_seconds':round(time.monotonic()-started,1),'scope':'application recovery on existing Docker/KVM/Cube host; not bare-metal or Cube database disaster recovery'}
 print('RESTORED AGENT CONTINUITY VERIFIED',flush=True)
finally:
 cleanup_ok=True
 if worker_started:
  subprocess.run(['docker','stop','--time','15',WORKER],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  # Failed rehearsals must reconcile their own ledger before production can dispatch again.
  c=con(RECOVERY/'data/provider.sqlite3');remaining=c.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0];c.close()
  if remaining:
   cleanup_code='from provider.db import Store;from provider.worker import Worker;from provider.adapter import DockerAdapter;from provider.cube import CubeAdapter;from provider.vm import VMAdapter;s=Store();Worker(s,{"container":DockerAdapter(),"microvm":CubeAdapter(),"vm":VMAdapter()}).recover();assert not s.query("SELECT id FROM runtime_leases WHERE state!=?",("RELEASED",))'
   repair=subprocess.run(['docker','run','--rm','--network','host','--user','10001:10001','--group-add',gid,'-v',str(RECOVERY/'data')+':/data','-v','/var/run/docker.sock:/var/run/docker.sock','-v','/run/agentone-vm:/run/agentone-vm:ro',image,'python','-c',cleanup_code],capture_output=True)
   cleanup_ok=repair.returncode==0
 for name in [WORKER,API]:subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 assert cleanup_ok,'Recovery cleanup unresolved; keep production paused and inspect restored lease ledger'
 for unit in reversed(units):run(['systemctl','start',unit])
if report:
 (ROOT/'evidence/p6/backup-restore.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2),flush=True)
