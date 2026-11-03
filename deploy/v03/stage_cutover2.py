"""Root-only staged cutover, latest private backups, additive migration and no DB overwrite."""
import contextlib,traceback
import argparse,fcntl,hashlib,json,os,secrets,shutil,sqlite3,subprocess,time,signal
from collections import Counter
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler,HTTPCookieProcessor
from http.cookiejar import CookieJar
from urllib.error import HTTPError

ROOT=Path('/opt/agent-one-lab');LIVE=Path('/var/lib/agent-one-lab');PRIVATE=Path('/etc/agent-one-lab');IDENTITY=Path('/var/lib/agent-one-console-v02')
UNITS=['agentone-console-lab','agentone-provider-lab']

def run(args,**kw):return subprocess.run(args,check=True,text=True,timeout=kw.pop('timeout',120),**kw)
def idle():
    with contextlib.closing(sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)) as con:
        assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
        assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
        tables={r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'capability_resource_leases' in tables:assert con.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED'").fetchone()[0]==0
    check="from provider.vm import VMAdapter;assert VMAdapter().list_managed()==[]"
    run(['docker','exec','agentone-provider-lab-worker-1','python','-c',check],capture_output=True,timeout=30)
def check_health(revision):
    opener=build_opener(ProxyHandler({}))
    for _ in range(100):
        try:
            with opener.open('http://127.0.0.1:18100/health',timeout=1) as response:r=json.load(response)
            assert r['revision']==revision and r['product_version']=='0.3.0-preview.2' and r['status']=='ok' and isinstance(r['worker_heartbeat_age'],(float,int)) and r['worker_heartbeat_age']<10
            return r
        except (OSError,AssertionError,KeyError):time.sleep(.5)
    raise RuntimeError('New services unhealthy')
def private_json(path,value):
    path.write_text(json.dumps(value,indent=2)+'\n');os.chown(path,0,10001);path.chmod(0o640)
def console_check():
    url='http://192.168.12.215:18180';report={}
    op=build_opener(ProxyHandler({}))
    for _ in range(60):
        try:
            with op.open(url+'/console/v2/',timeout=2) as response:page=response.read().decode()
            assert 'v0.3.0-preview.2' in page;break
        except (OSError,AssertionError):time.sleep(.5)
    else:raise RuntimeError('Stage console unhealthy')
    for asset in ['platform.js','harness.js','long_memory.js','conversation.js','boot.js']:
        with op.open(url+'/console/v2/static/'+asset,timeout=3) as r:assert r.status==200
    delivery=json.loads((PRIVATE/'v02-accounts-delivery.json').read_text())
    for username in ['developer','reviewer']:
        account=next(a for a in delivery['accounts'] if a['username']==username);jar=CookieJar();client=build_opener(ProxyHandler({}),HTTPCookieProcessor(jar))
        req=Request(url+'/console/v2/api/login',data=json.dumps({'username':username,'password':account['password']}).encode(),headers={'Content-Type':'application/json','Origin':url})
        with client.open(req,timeout=5) as response:login=json.load(response)
        with client.open(url+'/console/v2/api/me',timeout=5) as response:who=json.load(response)
        assert who['user']['role']==('admin' if username=='reviewer' else 'developer')
        try:
            with client.open(url+'/console/v2/api/platform/providers',timeout=10) as response:providers=json.load(response)
            assert username=='reviewer' and len(providers)==1;report['admin_bff_management']=True
        except HTTPError as error:assert username=='developer' and error.code==403;report['developer_bff_management_denied']=True
        with client.open(url+'/console/v2/api/harness/templates',timeout=10) as response:assert len(json.load(response))==3
        req=Request(url+'/console/v2/api/logout',data=b'{}',headers={'Content-Type':'application/json','Origin':url,'X-CSRF-Token':login['csrf']})
        with client.open(req,timeout=5) as response:assert response.status==200
    return report|{'existing_password_login_both_roles':True,'static_assets':True,'preview_badge':True}

def main():
    p=argparse.ArgumentParser();p.add_argument('--source',required=True);args=p.parse_args();source=Path(args.source).resolve();manifest=json.loads((source/'STAGE-RELEASE.json').read_text());os.umask(0o077)
    for name,sha in manifest['source_sha256'].items():assert hashlib.sha256((source/name).read_bytes()).hexdigest()==sha
    def interrupted(signum,frame):raise RuntimeError('Stage deployment interrupted')
    for signum in (signal.SIGHUP,signal.SIGTERM,signal.SIGINT):signal.signal(signum,interrupted)
    revision='agentone-v0.3.0-preview.2-'+manifest['source_revision']
    with open('/run/agentone-v03-rehearsal.lock','a') as lock,open('/run/agentone-v02-rehearsal.lock','a') as oldlock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(oldlock,fcntl.LOCK_EX|fcntl.LOCK_NB);idle()
        assert shutil.disk_usage(ROOT).free>4*1024**3
        report={'complete':False,'revision':revision,'schema':17,'product_version':manifest['product_version'],'source_revision':manifest['source_revision'],'production_database_overwritten':False}
        directory=ROOT/'releases'/('v03-preview2-'+time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3));directory.mkdir(parents=True,mode=0o700)
        report['server_private_release_directory']=str(directory)
        backup=directory/'backup';backup.mkdir(mode=0o700);report['backup']=str(backup)
        provider_compose=ROOT/'deploy/p1/compose.yaml';console_compose=ROOT/'deploy/p5a1/compose.yaml';env_path=ROOT/'deploy/p1/.env'
        dropin=Path('/etc/systemd/system/agentone-vm-broker.service.d/30-v03-stage.conf')
        previous={str(p):p.read_bytes() if p.exists() else None for p in [provider_compose,console_compose,env_path,dropin]}
        oldimages={name:run(['docker','inspect','--format','{{.Image}}',ref],capture_output=True).stdout.strip() for name,ref in [('provider','agentone-provider-lab-api-1'),('console','agentone-console-lab-console-1')]}
        report['previous_images']=oldimages;images={}
        for kind in ['provider','console']:
            base='agentone-stage-base:'+kind+'-'+oldimages[kind][7:19];run(['docker','tag',oldimages[kind],base])
            tag='agentone-'+kind+'-lab:v03-preview2-'+manifest['source_revision']
            with (directory/(kind+'-build.log')).open('w') as log:run(['docker','build','--pull=false','--network','none','--build-arg','BASE='+base,'-f',str(source/(kind.title()+'.Dockerfile')),'-t',tag,str(source)],stdout=log,stderr=subprocess.STDOUT,timeout=180)
            images[kind]=run(['docker','image','inspect',tag,'--format','{{.Id}}'],capture_output=True).stdout.strip()
        report['images']=images
        for kind,code in [('provider','from provider.api import app;from provider.worker import Worker'),('console','from console.v2_app import create_app')]:
            run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--tmpfs','/data:uid=10001,gid=10001,mode=0700,size=16m',images[kind],'python','-c',code],capture_output=True,timeout=30)
        stopped=False;admission_open=False
        try:
            stopped=True
            for unit in UNITS:run(['systemctl','stop',unit])
            # Worker is now stopped; only read DB state for the second idle check.
            with contextlib.closing(sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)) as con:
                assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
                assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
            shutil.copytree(LIVE,backup/'data');shutil.copytree(PRIVATE,backup/'private');shutil.copytree(IDENTITY,backup/'identity')
            for index,(name,data) in enumerate(previous.items()):
                if data is not None:(backup/('deployment-'+str(index))).write_bytes(data)
            with contextlib.closing(sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)) as old,contextlib.closing(sqlite3.connect(backup/'provider-consistent.sqlite3')) as new:
                old.backup(new);assert new.execute('PRAGMA quick_check').fetchone()[0]=='ok'
            report['database_backup_sha256']=hashlib.sha256((backup/'provider-consistent.sqlite3').read_bytes()).hexdigest()
            restore=directory/'restore-check';shutil.copytree(backup/'data',restore);shutil.copy2(backup/'provider-consistent.sqlite3',restore/'provider.sqlite3')
            for suffix in ['-wal','-shm']:(restore/('provider.sqlite3'+suffix)).unlink(missing_ok=True)
            for path in [restore,*restore.rglob('*')]:os.chown(path,10001,10001,follow_symlinks=False)
            with (directory/'restore-migration.log').open('w') as log:run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','-e','PROVIDER_DATA=/data','--mount','type=bind,src='+str(restore)+',dst=/data',images['provider'],'python','-m','validation.v03_candidate_migration'],stdout=log,stderr=subprocess.STDOUT,timeout=90)
            report['restore_and_migration']=json.loads((restore/'migration-result.json').read_text());assert report['restore_and_migration']['passed']
            users=json.loads((PRIVATE/'users.json').read_text())
            with contextlib.closing(sqlite3.connect(backup/'provider-consistent.sqlite3')) as con:
                for owner,record in users.items():record['grants']=[r[0] for r in con.execute('SELECT permission FROM owner_grants WHERE owner=?',(owner,))]
            with contextlib.closing(sqlite3.connect('file:'+str(IDENTITY/'accounts.sqlite3')+'?mode=ro',uri=True)) as con:
                assert con.execute("SELECT owner,role FROM accounts WHERE username='reviewer' AND enabled=1").fetchone()==('v02-reviewer','admin')
                assert con.execute("SELECT owner,role FROM accounts WHERE username='developer' AND enabled=1").fetchone()==('v02-developer','developer')
            users['v02-reviewer']['grants']=sorted(set(users['v02-reviewer']['grants'])|{'platform:manage'})
            for owner in ['v02-reviewer','v02-developer']:
                users[owner]['grants']=sorted(set(users[owner]['grants'])|{'memory:read','memory:write'})
            validation_owner='v03-stage-'+manifest['source_revision']
            assert validation_owner not in users
            users[validation_owner]={'role':'user','token':secrets.token_urlsafe(40),'grants':['register','publish','invoke','workspace_write','memory:read','memory:write']}
            private_json(PRIVATE/'users.json',users);report['explicit_platform_grant']='v02-reviewer';report['stage_validation_owner']=validation_owner
            env=[line for line in env_path.read_text().splitlines() if not line.startswith(('PROVIDER_IMAGE=','PROVIDER_REVISION='))]
            env += ['PROVIDER_IMAGE='+images['provider'],'PROVIDER_REVISION='+revision];env_path.write_text('\n'.join(env)+'\n')
            compose=provider_compose.read_text();assert compose.count('  api:\n')==1
            api=compose.split('  api:\n',1)[1].split('\n  worker:',1)[0]
            assert 'group_add:' in api and '/var/run/docker.sock:/var/run/docker.sock:ro' in api and '/run/agentone-vm:/run/agentone-vm:ro' in api
            text=console_compose.read_text();assert text.count(oldimages['console'])==1;console_compose.write_text(text.replace(oldimages['console'],images['console']))
            dropin.parent.mkdir(exist_ok=True);dropin.write_text('[Service]\nWorkingDirectory='+str(source)+'\n')
            run(['systemctl','daemon-reload']);run(['systemctl','restart','agentone-vm-broker'])
            with (directory/'live-migration.log').open('w') as log:run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--mount','type=bind,src='+str(LIVE)+',dst=/data',images['provider'],'python','-c','from provider.db import Store;Store().init()'],stdout=log,stderr=subprocess.STDOUT,timeout=60)
            run(['systemctl','start','agentone-provider-lab']);report['health']=check_health(revision)
            with (directory/'live-smoke.log').open('w') as log:run(['docker','exec','agentone-provider-lab-api-1','python','-m','validation.v03_stage2_smoke','--bootstrap','--owner',validation_owner],stdout=log,stderr=subprocess.STDOUT,timeout=650)
            report['live_smoke']=json.loads((directory/'live-smoke.log').read_text());assert report['live_smoke']['passed']
            report['phase']='retention'
            after=directory/'after-check.sqlite3'
            with contextlib.closing(sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)) as live,contextlib.closing(sqlite3.connect(after)) as snapshot:
                live.backup(snapshot);assert snapshot.execute('PRAGMA quick_check').fetchone()[0]=='ok'
            with contextlib.closing(sqlite3.connect(backup/'provider-consistent.sqlite3')) as old,contextlib.closing(sqlite3.connect(after)) as current:
                names=[r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT IN ('schema_version','infra_registry_control')")]
                for table in names:
                    before=Counter(tuple(r) for r in old.execute('SELECT * FROM "'+table+'"'));afterrows=Counter(tuple(r) for r in current.execute('SELECT * FROM "'+table+'"'));assert not before-afterrows,'Legacy row changed in '+table
                for path,sha in old.execute('SELECT path,sha256 FROM artifacts'):assert hashlib.sha256((LIVE/path).read_bytes()).hexdigest()==sha
            with contextlib.closing(sqlite3.connect(backup/'identity/accounts.sqlite3')) as old,contextlib.closing(sqlite3.connect('file:'+str(IDENTITY/'accounts.sqlite3')+'?mode=ro',uri=True)) as now:
                assert old.execute('SELECT * FROM accounts ORDER BY id').fetchall()==now.execute('SELECT * FROM accounts ORDER BY id').fetchall()
            report['legacy_rows_artifacts_and_accounts_preserved']=True
            report['phase']='open_console'
            admission_open=True;run(['systemctl','start','agentone-console-lab']);report['console']=console_check()
            report['health']=check_health(revision);report['services']={u:run(['systemctl','is-active',u],capture_output=True).stdout.strip() for u in UNITS+['agentone-vm-broker']}
            report['complete']=True;private_json(PRIVATE/'v03-active-release.json',report)
        except Exception as error:
            report['error_type']=type(error).__name__
            report['error_frames']=[{'file':Path(f.filename).name,'line':f.lineno} for f in traceback.extract_tb(error.__traceback__)[-4:]]
            if stopped and not admission_open:
                # No public Console admission: restore deployment, preserving additive DB and known self-test writes.
                for unit in UNITS:run(['systemctl','stop',unit])
                for name,data in previous.items():
                    path=Path(name)
                    if data is None:path.unlink(missing_ok=True)
                    else:path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(data)
                if (backup/'private/users.json').exists():shutil.copy2(backup/'private/users.json',PRIVATE/'users.json')
                run(['systemctl','daemon-reload']);run(['systemctl','restart','agentone-vm-broker'])
                for unit in reversed(UNITS):run(['systemctl','start',unit])
                report['previous_deployment_restored_without_db_overwrite']=True
            else:report['recovery_action']='Preserve current DB and fix forward; never overwrite with old database'
        finally:
            (directory/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))
        raise SystemExit(not report['complete'])

if __name__=='__main__':main()
