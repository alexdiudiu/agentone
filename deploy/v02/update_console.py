"""Back up current state and replace only the Console image, preserving all sessions/data."""
import argparse,fcntl,json,os,re,secrets,shutil,sqlite3,time
from pathlib import Path
from urllib.request import build_opener,ProxyHandler
from rehearse_c1 import ROOT,LIVE,idle,broker_idle,run

def main():
 p=argparse.ArgumentParser();p.add_argument('--image',required=True);p.add_argument('--revision',required=True);args=p.parse_args();os.umask(0o077)
 if not re.fullmatch(r'[a-f0-9]{12,40}',args.revision):raise ValueError('Exact revision required')
 with open('/run/agentone-v02-rehearsal.lock','w') as lock:
  fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);idle();broker_idle()
  image=run(['docker','image','inspect',args.image,'--format','{{.Id}}'],capture_output=True).stdout.strip();assert image.startswith('sha256:')
  run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001',image,'python','-c','from console.v2_app import create_app'],capture_output=True,timeout=30)
  active_path=Path('/etc/agent-one-lab/v02-active-release.json');active=json.loads(active_path.read_text());compose=ROOT/'deploy/p5a1/compose.yaml';previous=compose.read_text();old_image=active['images']['console'];assert previous.count(old_image)==1
  directory=ROOT/'releases'/('v02-console-update-'+time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3));directory.mkdir();backup=directory/'backup';backup.mkdir();result={'complete':False,'source_revision':args.revision,'previous_image':old_image,'image':image,'backup':str(backup),'provider_restarted':False}
  run(['systemctl','stop','agentone-console-lab.service'])
  try:
   idle();shutil.copytree('/var/lib/agent-one-console-v02',backup/'identity');shutil.copytree('/etc/agent-one-lab',backup/'private')
   # SQLite auxiliary files can disappear while Provider remains running.
   shutil.copytree(LIVE,backup/'data',ignore=lambda directory,names:[name for name in names if name in {'provider.sqlite3','provider.sqlite3-wal','provider.sqlite3-shm'}])
   shutil.copy2(compose,backup/'console-compose.yaml')
   source=sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True);target=sqlite3.connect(backup/'provider-consistent.sqlite3');source.backup(target);assert target.execute('PRAGMA quick_check').fetchone()[0]=='ok';source.close();target.close()
   shutil.copy2(backup/'provider-consistent.sqlite3',backup/'data/provider.sqlite3')
   compose.write_text(previous.replace(old_image,image));run(['systemctl','start','agentone-console-lab.service'])
   opener=build_opener(ProxyHandler({}))
   for _ in range(60):
    try:
     with opener.open(active['url'],timeout=1) as r:assert r.status==200
     break
    except (OSError,AssertionError):time.sleep(.5)
   else:raise RuntimeError('Console did not become healthy')
   active['console_only_updates']=active.get('console_only_updates',[])+[{'source_revision':args.revision,'previous_image':old_image,'image':image,'backup':str(backup)}];active['images']['console']=image;active['console_source_revision']=args.revision
   active_path.write_text(json.dumps(active,indent=2)+'\n');result['complete']=True
  finally:
   if not result['complete']:
    compose.write_text(previous);run(['systemctl','restart','agentone-console-lab.service'])
   (directory/'public-result.json').write_text(json.dumps(result,indent=2)+'\n');print(json.dumps({'public_result':str(directory/'public-result.json'),'complete':result['complete']}))

if __name__=='__main__':main()
