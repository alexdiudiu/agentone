"""Capture final private deployment state with a SQLite writer fence; export hashes only."""
import json,subprocess
from pathlib import Path
root=Path(__file__).resolve().parents[1];local=json.loads((root/'evidence/v03/v03-release-deployment.json').read_text())
script='DIRECTORY='+repr(local['server_private_release_directory'])+'\n'+r'''
import contextlib,hashlib,json,os,shutil,sqlite3
from pathlib import Path
os.umask(0o077);release=Path(DIRECTORY);target=release/'post-deployment-backup';target.mkdir(mode=0o700)
live=Path('/var/lib/agent-one-lab');private=Path('/etc/agent-one-lab');identity=Path('/var/lib/agent-one-console-v02')
with contextlib.closing(sqlite3.connect(live/'provider.sqlite3',timeout=30)) as fence:
 fence.execute('BEGIN IMMEDIATE')
 assert fence.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
 assert fence.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
 assert fence.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED'").fetchone()[0]==0
 shutil.copytree(live,target/'data',symlinks=True);shutil.copytree(private,target/'private',symlinks=True)
 shutil.copytree('/var/lib/agent-one-memory-governance',target/'governance',symlinks=True)
 with contextlib.closing(sqlite3.connect('file:'+str(live/'provider.sqlite3')+'?mode=ro',uri=True)) as source,contextlib.closing(sqlite3.connect(target/'provider-consistent.sqlite3')) as out:source.backup(out)
 shutil.copy2(target/'provider-consistent.sqlite3',target/'data/provider.sqlite3')
 for suffix in ('-wal','-shm'):(target/'data'/('provider.sqlite3'+suffix)).unlink(missing_ok=True)
 with contextlib.closing(sqlite3.connect(target/'data/provider.sqlite3')) as con:
  assert con.execute('PRAGMA quick_check').fetchone()[0]=='ok'
  for path,sha in con.execute('SELECT path,sha256 FROM artifacts'):assert hashlib.sha256((target/'data'/path).read_bytes()).hexdigest()==sha
 fence.commit()
shutil.copytree(identity,target/'identity',symlinks=True)
with contextlib.closing(sqlite3.connect('file:'+str(identity/'accounts.sqlite3')+'?mode=ro',uri=True)) as source,contextlib.closing(sqlite3.connect(target/'identity/accounts-consistent.sqlite3')) as out:source.backup(out)
for name,path in {'provider-compose':'/opt/agent-one-lab/deploy/p1/compose.yaml','provider-env':'/opt/agent-one-lab/deploy/p1/.env','console-compose':'/opt/agent-one-lab/deploy/p5a1/compose.yaml','mcp-unit':'/etc/systemd/system/agentone-mcp-docs.service','broker-dropin':'/etc/systemd/system/agentone-vm-broker.service.d/30-v03-stage.conf','browser-apparmor':'/etc/apparmor.d/agentone-browser-v1'}.items():shutil.copy2(path,target/name)
r=json.loads((release/'PUBLIC-RESULT.json').read_text());assert r['complete']
r['post_deployment_backup']={'path':str(target),'provider_sha256':hashlib.sha256((target/'provider-consistent.sqlite3').read_bytes()).hexdigest(),'ledger_checkpoint':json.loads((target/'governance/ledger/head.json').read_text()),'private_configs_and_tls_captured':True,'artifact_hashes_verified':True}
for p in [release/'PUBLIC-RESULT.json',private/'v03-active-release.json']:p.write_text(json.dumps(r,indent=2)+'\n')
os.chown(private/'v03-active-release.json',0,10001);(private/'v03-active-release.json').chmod(0o640)
print(json.dumps(r))
'''
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=120)
if r.returncode:raise SystemExit('Final backup incomplete; private diagnostics not exported')
report=json.loads(r.stdout);(root/'evidence/v03/v03-release-deployment.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report['post_deployment_backup'],indent=2))
