"""Resume a closed-admission cutover from its latest backup and immutable built images."""
import argparse
import contextlib
from collections import Counter
import fcntl
import hashlib
import json
import os
from pathlib import Path
import runpy
import sqlite3
import subprocess
import traceback


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--release',required=True);args=parser.parse_args();directory=Path(args.release).resolve()
    assert directory.parent==Path('/opt/agent-one-lab/releases') and directory.name.startswith('v03-release-')
    report=json.loads((directory/'PUBLIC-RESULT.json').read_text());assert not report['complete']
    source=Path('/opt/agent-one-lab/releases/stage-sources')/report['source_revision'];manifest=json.loads((source/'STAGE-RELEASE.json').read_text())
    for name,sha in manifest['source_sha256'].items():assert hashlib.sha256((source/name).read_bytes()).hexdigest()==sha
    runtime=runpy.run_path(str(source/'deploy/v03/release_cutover.py'));run=runtime['run'];root=runtime['ROOT'];live=runtime['LIVE'];private=runtime['PRIVATE'];identity=runtime['IDENTITY'];backup=Path(report['backup']);images=report['images'];revision=report['revision']
    os.umask(0o077)
    with open('/run/agentone-v03-rehearsal.lock','a') as lock,open('/run/agentone-v02-rehearsal.lock','a') as old:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(old,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert subprocess.run(['systemctl','is-active','agentone-console-lab'],capture_output=True).returncode!=0
        assert subprocess.run(['systemctl','is-active','agentone-provider-lab'],capture_output=True).returncode!=0
        report.setdefault('repair_history',[]).append({k:report.pop(k) for k in ('error_type','error_frames') if k in report})
        report['repair_procedure_sha256']=hashlib.sha256((directory/'resume-procedure.py').read_bytes()).hexdigest()
        report['repair']='Root-owned certificate directory 0750 plus strict CA/server usage extensions; original private keys and file protections retained'
        try:
            pki=private/'mcp-v03';assert pki.stat().st_uid==0 and pki.stat().st_gid==10001;pki.chmod(0o750)
            runtime['install_runtime'](source,images['provider'],directory,report)
            compose=root/'deploy/p5a1/compose.yaml';text=compose.read_text()
            if images['console'] not in text:
                assert text.count(report['previous_images']['console'])==1;compose.write_text(text.replace(report['previous_images']['console'],images['console']))
            dropin=Path('/etc/systemd/system/agentone-vm-broker.service.d/30-v03-stage.conf');dropin.write_text('[Service]\nWorkingDirectory='+str(source)+'\n')
            run(['systemctl','daemon-reload']);run(['systemctl','restart','agentone-vm-broker'])
            with (directory/'live-migration.log').open('w') as log:
                run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--mount','type=bind,src='+str(live)+',dst=/data',images['provider'],'python','-c','from provider.db import Store;Store().init()'],stdout=log,stderr=subprocess.STDOUT,timeout=60)
            runtime['seed_deletions'](images['provider'],directory,report)
            run(['systemctl','start','agentone-provider-lab']);report['health']=runtime['check_health'](revision)
            with (directory/'live-smoke.log').open('w') as log:
                run(['docker','exec','agentone-provider-lab-api-1','python','-m','validation.v03_release_smoke','--owner',report['stage_validation_owner']],stdout=log,stderr=subprocess.STDOUT,timeout=1000)
            report['live_smoke']=json.loads((directory/'live-smoke.log').read_text());assert report['live_smoke']['passed']
            runtime['verify_restore'](images['provider'],directory,report);runtime['restart_acceptance'](images['provider'],revision,directory,report)
            after=directory/'after-check.sqlite3'
            with contextlib.closing(sqlite3.connect('file:'+str(live/'provider.sqlite3')+'?mode=ro',uri=True)) as original,contextlib.closing(sqlite3.connect(after)) as snapshot:original.backup(snapshot)
            with contextlib.closing(sqlite3.connect(backup/'provider-consistent.sqlite3')) as original,contextlib.closing(sqlite3.connect(after)) as current:
                tables=[r[0] for r in original.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT IN ('schema_version','infra_registry_control')")]
                for table in tables:
                    before=Counter(tuple(r) for r in original.execute('SELECT * FROM "'+table+'"'));now=Counter(tuple(r) for r in current.execute('SELECT * FROM "'+table+'"'));assert not before-now,'Old rows changed'
                for path,sha in original.execute('SELECT path,sha256 FROM artifacts'):assert hashlib.sha256((live/path).read_bytes()).hexdigest()==sha
            with contextlib.closing(sqlite3.connect(backup/'identity/accounts.sqlite3')) as original,contextlib.closing(sqlite3.connect('file:'+str(identity/'accounts.sqlite3')+'?mode=ro',uri=True)) as current:
                assert original.execute('SELECT * FROM accounts ORDER BY id').fetchall()==current.execute('SELECT * FROM accounts ORDER BY id').fetchall()
            report['legacy_rows_artifacts_and_accounts_preserved']=True
            report['phase']='open_console';run(['systemctl','start','agentone-console-lab']);report['console']=runtime['console_check']()
            report['health']=runtime['check_health'](revision);report['services']={u:run(['systemctl','is-active',u],capture_output=True).stdout.strip() for u in ['agentone-provider-lab','agentone-console-lab','agentone-vm-broker','agentone-mcp-docs']}
            report['complete']=True;runtime['private_json'](private/'v03-active-release.json',report)
        except Exception as error:
            report['error_type']=type(error).__name__;report['error_frames']=[{'file':Path(f.filename).name,'line':f.lineno} for f in traceback.extract_tb(error.__traceback__)[-4:]]
            if report.get('phase')!='open_console':run(['systemctl','stop','agentone-console-lab'])
            report['recovery_action']='Preserve latest DB and ledger; fix forward without overwriting data'
        finally:
            (directory/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))
    raise SystemExit(not report['complete'])


if __name__=='__main__':main()
