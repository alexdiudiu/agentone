"""Read-only Console update audit against its immediately preceding consistent backup."""
import argparse,hashlib,json,sqlite3,subprocess
from collections import Counter
from pathlib import Path
from urllib.request import build_opener,ProxyHandler

def main():
 p=argparse.ArgumentParser();p.add_argument('--output',required=True);args=p.parse_args()
 active=json.loads(Path('/etc/agent-one-lab/v02-active-release.json').read_text());update=active['console_only_updates'][-1];backup=Path(update['backup'])
 current=sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True);previous=sqlite3.connect('file:'+str(backup/'provider-consistent.sqlite3')+'?mode=ro',uri=True)
 assert current.execute('PRAGMA quick_check').fetchone()[0]=='ok'
 retained=[]
 for (table,) in previous.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
  before=Counter(tuple(r) for r in previous.execute('SELECT * FROM "'+table+'"'));after=Counter(tuple(r) for r in current.execute('SELECT * FROM "'+table+'"'));assert not before-after,table;retained.append(table)
 artifacts=previous.execute('SELECT path,sha256 FROM artifacts').fetchall()
 for path,sha in artifacts:assert hashlib.sha256((Path('/var/lib/agent-one-lab')/path).read_bytes()).hexdigest()==sha
 identity=sqlite3.connect('file:/var/lib/agent-one-console-v02/accounts.sqlite3?mode=ro',uri=True);old_identity=sqlite3.connect('file:'+str(backup/'identity/accounts.sqlite3')+'?mode=ro',uri=True)
 assert identity.execute('SELECT * FROM accounts ORDER BY id').fetchall()==old_identity.execute('SELECT * FROM accounts ORDER BY id').fetchall()
 services={}
 for unit in ('agentone-provider-lab','agentone-console-lab','agentone-vm-broker'):
  subprocess.run(['systemctl','is-active','--quiet',unit],check=True);subprocess.run(['systemctl','is-enabled','--quiet',unit],check=True);services[unit]='active/enabled'
 for name,kind in [('agentone-provider-lab-api-1','provider'),('agentone-provider-lab-worker-1','provider'),('agentone-console-lab-console-1','console')]:assert subprocess.check_output(['docker','inspect',name,'--format','{{.Image}}'],text=True).strip()==active['images'][kind]
 opener=build_opener(ProxyHandler({}))
 with opener.open('http://127.0.0.1:18100/health',timeout=5) as response:health=json.load(response)
 assert health['status']=='ok' and health['worker_heartbeat_age']<10
 with opener.open(active['url'],timeout=5) as response:assert response.status==200
 report={'passed':True,'url':active['url'],'console_source_revision':update['source_revision'],'images':active['images'],'latest_backup':str(backup),'business_tables_retained':len(retained),'artifact_files_verified':len(artifacts),'account_definitions_unchanged':True,'provider_restarted':update['provider_restarted'] if 'provider_restarted' in update else False,'services':services,'health':health,'unreleased_leases':current.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]}
 Path(args.output).write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))
if __name__=='__main__':main()
