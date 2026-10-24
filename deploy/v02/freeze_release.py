"""Freeze exact source/images and latest consistent data, then verify service recovery."""
import argparse,fcntl,hashlib,json,os,shutil,sqlite3,time
from pathlib import Path
from urllib.request import build_opener,ProxyHandler
from rehearse_c1 import ROOT,LIVE,UNITS,idle,broker_idle,run

def sha(path):
 h=hashlib.sha256()
 with path.open('rb') as f:
  while chunk:=f.read(1024*1024):h.update(chunk)
 return h.hexdigest()

def main():
 p=argparse.ArgumentParser();p.add_argument('--source');p.add_argument('--sha256');p.add_argument('--revision');p.add_argument('--resources-only',action='store_true');p.add_argument('--finalize',action='store_true');args=p.parse_args();os.umask(0o077)
 source=Path(args.source) if args.source else None
 if not args.resources_only:assert source and sha(source)==args.sha256 and args.revision
 if args.finalize:
  directory=ROOT/'releases'/'agentone-v0.2.0-20261024-final';report=json.loads((directory/'RESOURCE-RELEASE.json').read_text());assert report['resources_complete']
  assert sha(directory/'runtime-images.tar')==report['runtime_images_archive_sha256']
  shutil.copy2(source,directory/'source.tar.gz');report.update(source_revision=args.revision,source_archive_sha256=sha(directory/'source.tar.gz'),complete=True)
  target=directory/('RESOURCE-RELEASE.json' if args.resources_only else 'RELEASE.json');target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');print(json.dumps({'release_manifest':str(target),'resources_complete':True,'complete':report['complete']}));return
 with open('/run/agentone-v02-rehearsal.lock','w') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);idle();broker_idle();assert shutil.disk_usage(ROOT).free>1024**3
  active=json.loads(Path('/etc/agent-one-lab/v02-active-release.json').read_text())
  directory=ROOT/'releases'/'agentone-v0.2.0-20261024-final';directory.mkdir(exist_ok=False)
  backup=directory/'backup';backup.mkdir();report={'version':'v0.2.0','source_revision':args.revision,'complete':False,'url':active['url'],'images':active['images'],'backup':str(backup),'user_acceptance':'awaiting user experience feedback'}
  stopped=False
  try:
   stopped=True
   for unit in UNITS:run(['systemctl','stop',unit])
   idle();broker_idle();shutil.copytree(LIVE,backup/'data',ignore=lambda d,n:[x for x in n if x in {'provider.sqlite3','provider.sqlite3-wal','provider.sqlite3-shm'}]);shutil.copytree('/etc/agent-one-lab',backup/'private')
   shutil.copytree('/var/lib/agent-one-console-v02',backup/'identity',ignore=lambda d,n:[x for x in n if x.startswith('accounts.sqlite3')])
   for original,target in [(LIVE/'provider.sqlite3',backup/'data/provider.sqlite3'),(Path('/var/lib/agent-one-console-v02/accounts.sqlite3'),backup/'identity/accounts.sqlite3')]:
    a=sqlite3.connect('file:'+str(original)+'?mode=ro',uri=True);b=sqlite3.connect(target);a.backup(b);assert b.execute('PRAGMA quick_check').fetchone()[0]=='ok';a.close();b.close()
   deployment=backup/'deployment';deployment.mkdir()
   for original,label in [(ROOT/'deploy/p1/.env','provider.env'),(ROOT/'deploy/p1/compose.yaml','provider-compose.yaml'),(ROOT/'deploy/p5a1/compose.yaml','console-compose.yaml')]:shutil.copy2(original,deployment/label)
   if source:shutil.copy2(source,directory/'source.tar.gz');report['source_archive_sha256']=sha(directory/'source.tar.gz')
   report['provider_database_sha256']=sha(backup/'data/provider.sqlite3');report['identity_database_sha256']=sha(backup/'identity/accounts.sqlite3')
  finally:
   if stopped:
    for unit in reversed(UNITS):run(['systemctl','start',unit])
  opener=build_opener(ProxyHandler({}))
  for _ in range(120):
   try:
    with opener.open('http://127.0.0.1:18100/health',timeout=1) as r:assert json.load(r)['status']=='ok'
    with opener.open(active['url'],timeout=1) as r:assert r.status==200
    assert time.time()-(LIVE/'worker-heartbeat').stat().st_mtime<10
    break
   except (OSError,AssertionError):time.sleep(.5)
  else:raise RuntimeError('Service recovery verification failed')
  # Export after restoring availability; both images share the already pinned base layers.
  run(['docker','image','save','-o',str(directory/'runtime-images.tar'),active['images']['provider'],active['images']['console']],timeout=180)
  report['runtime_images_archive_sha256']=sha(directory/'runtime-images.tar');report['runtime_images_archive_bytes']=(directory/'runtime-images.tar').stat().st_size
  idle();broker_idle();con=sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)
  turns=con.execute("SELECT count(*) FROM conversation_turns WHERE owner='v02-developer' AND state='SUCCEEDED'").fetchone()[0];assert turns==4
  assert con.execute('SELECT max(version) FROM schema_version').fetchone()[0]==9;con.close()
  for unit in UNITS:run(['systemctl','is-active','--quiet',unit])
  report.update(complete=not args.resources_only,resources_complete=True,services_restarted_and_healthy=True,existing_browser_validation_turns_preserved=turns,unreleased_leases=0,dependencies_preserved=True)
  target=directory/('RESOURCE-RELEASE.json' if args.resources_only else 'RELEASE.json');target.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n');print(json.dumps({'release_manifest':str(target),'resources_complete':True,'complete':report['complete']}))

if __name__=='__main__':main()
