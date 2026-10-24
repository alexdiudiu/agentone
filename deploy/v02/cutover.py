"""Authorized single-node v0.2 cutover. Backs up latest state; never restores over new data."""
import argparse,hashlib,json,os,re,secrets,shutil,sqlite3,subprocess,time
from pathlib import Path
from urllib.request import urlopen,build_opener,ProxyHandler
from rehearse_c1 import LIVE,ROOT,UNITS,idle,broker_idle,run
import fcntl

PRIVATE=Path('/etc/agent-one-lab')
IDENTITY=Path('/var/lib/agent-one-console-v02')

def write_private(path,value):
 path.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');os.chown(path,0,10001);path.chmod(0o640)

def main():
 p=argparse.ArgumentParser();p.add_argument('--provider-image',required=True);p.add_argument('--console-image',required=True);p.add_argument('--revision',required=True);args=p.parse_args()
 if not re.fullmatch(r'[a-f0-9]{12,40}',args.revision):raise ValueError('Exact source revision required')
 os.umask(0o077)
 with open('/run/agentone-v02-rehearsal.lock','w') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);idle();broker_idle()
  images={k:run(['docker','image','inspect',v,'--format','{{.Id}}'],capture_output=True).stdout.strip() for k,v in [('provider',args.provider_image),('console',args.console_image)]}
  assert all(v.startswith('sha256:') for v in images.values())
  assert shutil.disk_usage(ROOT).free>2*1024**3,'Insufficient backup space'
  for kind,code in [('provider','from provider.api import app;from provider.worker import Worker'),('console','from console.v2_app import create_app;from console.accounts import Accounts')]:
   run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--tmpfs','/data:size=16m,uid=10001,gid=10001,mode=0700',images[kind],'python','-c',code],capture_output=True,timeout=30)
  assert not (PRIVATE/'v02-active-release.json').exists(),'Already deployed: inspect active release instead of rerunning setup'
  directory=ROOT/'releases'/('v02-cutover-'+time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3));directory.mkdir(parents=True,exist_ok=False)
  backup=directory/'backup';backup.mkdir();public={'source_revision':args.revision,'images':images,'backup':str(backup),'complete':False,'production_data_overwritten':False}
  files=[ROOT/'deploy/p1/.env',ROOT/'deploy/p1/compose.yaml',ROOT/'deploy/p5a1/compose.yaml']
  stopped=False;started=False
  try:
   stopped=True
   for unit in UNITS:run(['systemctl','stop',unit])
   idle();broker_idle();shutil.copytree(LIVE,backup/'data');shutil.copytree(PRIVATE,backup/'private')
   for i,f in enumerate(files):shutil.copy2(f,backup/('deployment-'+str(i)))
   if IDENTITY.exists():shutil.copytree(IDENTITY,backup/'identity')
   source=sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True);target=sqlite3.connect(backup/'provider-consistent.sqlite3');source.backup(target);assert target.execute('PRAGMA quick_check').fetchone()[0]=='ok';target.close();source.close()
   restored=directory/'restore-check';shutil.copytree(backup/'data',restored);shutil.copy2(backup/'provider-consistent.sqlite3',restored/'provider.sqlite3')
   for suffix in ('-wal','-shm'):(restored/('provider.sqlite3'+suffix)).unlink(missing_ok=True)
   for f in [restored,*restored.rglob('*')]:os.chown(f,10001,10001,follow_symlinks=False)
   with (directory/'restore-check.log').open('w') as log:run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','-v',str(restored)+':/data',images['provider'],'python','-m','validation.v02_remote_migration'],stdout=log,stderr=subprocess.STDOUT,timeout=90)
   public['restore_and_migration']=json.loads((restored/'migration-result.json').read_text())
   users=json.loads((PRIVATE/'users.json').read_text());con=sqlite3.connect(LIVE/'provider.sqlite3')
   # Preserve the actual existing grants across the service startup's authoritative seed.
   for owner,record in users.items():record['grants']=[r[0] for r in con.execute('SELECT permission FROM owner_grants WHERE owner=?',(owner,))]
   con.close()
   delivery_path=PRIVATE/'v02-accounts-delivery.json'
   if delivery_path.exists():delivery=json.loads(delivery_path.read_text())
   else:
    delivery={'url':'http://192.168.12.215:18180/console/v2/','accounts':[{ 'username':name,'owner':owner,'role':role,'password':secrets.token_urlsafe(24)} for name,owner,role in [('developer','v02-developer','developer'),('reviewer','v02-reviewer','admin')]]}
    delivery_path.write_text(json.dumps(delivery,ensure_ascii=False,indent=2)+'\n');delivery_path.chmod(0o600)
   for a in delivery['accounts']:
    if a['owner'] not in users:users[a['owner']]={'role':'user','token':secrets.token_urlsafe(40),'grants':['register','publish','invoke','workspace_write','model:deepseek-anthropic-v1']}
   write_private(PRIVATE/'users.json',users)
   IDENTITY.mkdir(mode=0o700,exist_ok=True);os.chown(IDENTITY,10001,10001);IDENTITY.chmod(0o700)
   setup="""import json,sys,sqlite3
from console.accounts import Accounts
a=Accounts('/identity');data=json.load(sys.stdin)
c=sqlite3.connect(a.path);rows={r[0]:(r[1],r[2]) for r in c.execute('SELECT username,owner,role FROM accounts')};c.close()
for r in data['accounts']:
 if r['username'] in rows:assert rows[r['username']]==(r['owner'],r['role'])
 else:a.create(r['username'],r['password'],r['owner'],r['role'])
"""
   with (directory/'identity-setup.log').open('w') as log:run(['docker','run','--rm','-i','--network','none','--read-only','--user','10001:10001','-v',str(IDENTITY)+':/identity',images['console'],'python','-c',setup],input=json.dumps(delivery),stdout=log,stderr=subprocess.STDOUT,timeout=30)
   write_private(PRIVATE/'console-v02.json',{'bind':'192.168.12.215','port':18180,'origins':['http://192.168.12.215:18180'],'secure_cookie':False,'provider_origin':'http://127.0.0.1:18100'})
   env=files[0].read_text().splitlines();updates={'PROVIDER_IMAGE':images['provider'],'PROVIDER_REVISION':'agentone-v0.2.0-'+args.revision}
   env=[line for line in env if not any(line.startswith(k+'=') for k in updates)]+[k+'='+v for k,v in updates.items()];files[0].write_text('\n'.join(env)+'\n')
   console='''name: agentone-console-lab
services:
  console:
    image: IMAGE
    command: ["python", "-m", "console.v2_main"]
    network_mode: host
    read_only: true
    user: '10001:10001'
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]
    pids_limit: 64
    mem_limit: 256m
    cpus: 0.5
    restart: unless-stopped
    volumes:
      - /etc/agent-one-lab/console-v02.json:/run/secrets/console-v02.json:ro
      - /etc/agent-one-lab/users.json:/run/secrets/users.json:ro
      - /var/lib/agent-one-console-v02:/identity
'''.replace('IMAGE',images['console']);files[2].write_text(console)
   with (directory/'production-migration.log').open('w') as log:run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','-v',str(LIVE)+':/data',images['provider'],'python','-c','from provider.db import Store;s=Store();s.init()'],stdout=log,stderr=subprocess.STDOUT,timeout=60)
   provider_started_at=time.time();run(['systemctl','start','agentone-provider-lab.service']);started=True
   opener=build_opener(ProxyHandler({}))
   for _ in range(120):
    try:
     with opener.open('http://127.0.0.1:18100/health',timeout=1) as response:assert json.load(response)['status']=='ok'
     assert provider_started_at<=(LIVE/'worker-heartbeat').stat().st_mtime<=time.time() and time.time()-(LIVE/'worker-heartbeat').stat().st_mtime<10
     break
    except (OSError,AssertionError):time.sleep(.5)
   else:raise RuntimeError('New Provider/Worker did not become healthy')
   run(['systemctl','start','agentone-console-lab.service'])
   for _ in range(60):
    try:
     with opener.open(delivery['url'],timeout=1) as response:assert response.status==200
     break
    except (OSError,AssertionError):time.sleep(.5)
   else:raise RuntimeError('New Console did not become healthy')
   old=sqlite3.connect(backup/'provider-consistent.sqlite3');current=sqlite3.connect(LIVE/'provider.sqlite3')
   from collections import Counter
   names=[r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name!='schema_version'")]
   for table in names:
    before=Counter(tuple(r) for r in old.execute('SELECT * FROM "'+table+'"'));after=Counter(tuple(r) for r in current.execute('SELECT * FROM "'+table+'"'));assert not before-after,'Legacy rows changed: '+table
   for name,sha in old.execute('SELECT path,sha256 FROM artifacts'):assert hashlib.sha256((LIVE/name).read_bytes()).hexdigest()==sha
   old.close();current.close();public['legacy_rows_and_artifacts_retained']=True
   public.update({'complete':True,'url':delivery['url'],'schema':9,'account_names':[a['username'] for a in delivery['accounts']],'independent_identity_persisted':True,'dependencies_preserved':True})
   write_private(PRIVATE/'v02-active-release.json',public)
  finally:
   if stopped and not started:
    # No new API/Worker has accepted work. Preserve the DB (including additive tables).
    for i,f in enumerate(files):
     old=backup/('deployment-'+str(i))
     if old.exists():shutil.copy2(old,f)
    if (backup/'private/users.json').exists():shutil.copy2(backup/'private/users.json',PRIVATE/'users.json')
    for unit in reversed(UNITS):run(['systemctl','start',unit])
    public['old_services_restored']=True
   if started and not public['complete']:public['recovery_action']='Preserve new database; inspect services and fix forward. Do not restore old DB over new work.'
   (directory/'public-result.json').write_text(json.dumps(public,ensure_ascii=False,indent=2)+'\n');print(json.dumps({'public_result':str(directory/'public-result.json'),'complete':public['complete']}))

if __name__=='__main__':main()
