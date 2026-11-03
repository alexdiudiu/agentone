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
            assert r['revision']==revision and r['product_version']=='0.3.0' and r['status']=='ok' and isinstance(r['worker_heartbeat_age'],(float,int)) and r['worker_heartbeat_age']<10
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
            assert 'v0.3.0' in page;break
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
    revision='agentone-v0.3.0-'+manifest['source_revision']
    with open('/run/agentone-v03-rehearsal.lock','a') as lock,open('/run/agentone-v02-rehearsal.lock','a') as oldlock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(oldlock,fcntl.LOCK_EX|fcntl.LOCK_NB);idle()
        assert shutil.disk_usage(ROOT).free>4*1024**3
        report={'complete':False,'revision':revision,'schema':18,'product_version':manifest['product_version'],'source_revision':manifest['source_revision'],'production_database_overwritten':False}
        directory=ROOT/'releases'/('v03-release-'+time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3));directory.mkdir(parents=True,mode=0o700)
        report['server_private_release_directory']=str(directory)
        backup=directory/'backup';backup.mkdir(mode=0o700);report['backup']=str(backup)
        provider_compose=ROOT/'deploy/p1/compose.yaml';console_compose=ROOT/'deploy/p5a1/compose.yaml';env_path=ROOT/'deploy/p1/.env'
        dropin=Path('/etc/systemd/system/agentone-vm-broker.service.d/30-v03-stage.conf')
        previous={str(p):p.read_bytes() if p.exists() else None for p in [provider_compose,console_compose,env_path,dropin,Path('/etc/systemd/system/agentone-mcp-docs.service'),Path('/etc/apparmor.d/agentone-browser-v1')]}
        oldimages={name:run(['docker','inspect','--format','{{.Image}}',ref],capture_output=True).stdout.strip() for name,ref in [('provider','agentone-provider-lab-api-1'),('console','agentone-console-lab-console-1')]}
        report['previous_images']=oldimages;images={}
        for kind in ['provider','console']:
            base='agentone-stage-base:'+kind+'-'+oldimages[kind][7:19];run(['docker','tag',oldimages[kind],base])
            tag='agentone-'+kind+'-lab:v03-release-'+manifest['source_revision']
            with (directory/(kind+'-build.log')).open('w') as log:run(['docker','build','--pull=false','--network','none','--build-arg','BASE='+base,'-f',str(source/(kind.title()+'.Dockerfile')),'-t',tag,str(source)],stdout=log,stderr=subprocess.STDOUT,timeout=180)
            images[kind]=run(['docker','image','inspect',tag,'--format','{{.Id}}'],capture_output=True).stdout.strip()
        report['images']=images
        for kind,code in [('provider','from provider.api import app;from provider.worker import Worker;from provider.browser_published import PublishedBrowser;assert PublishedBrowser.__new__(PublishedBrowser).implementation_sha256.startswith("sha256:")'),('console','from console.v2_app import create_app')]:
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
                users[owner]['grants']=sorted(set(users[owner]['grants'])|{'memory:read','memory:write','capability:browser','capability:code','capability:mcp_remote'})
            validation_owner='v03-stage-'+manifest['source_revision']
            assert validation_owner not in users
            users[validation_owner]={'role':'user','token':secrets.token_urlsafe(40),'grants':['register','publish','invoke','workspace_write','memory:read','memory:write','capability:browser','capability:code','capability:mcp_remote','model:deepseek-anthropic-v1']}
            private_json(PRIVATE/'users.json',users);report['explicit_platform_grant']='v02-reviewer';report['stage_validation_owner']=validation_owner
            env=[line for line in env_path.read_text().splitlines() if not line.startswith(('PROVIDER_IMAGE=','PROVIDER_REVISION='))]
            env=[line for line in env if not line.startswith('PROVIDER_CPU_BUDGET=')]
            env += ['PROVIDER_IMAGE='+images['provider'],'PROVIDER_REVISION='+revision,'PROVIDER_CPU_BUDGET=4'];env_path.write_text('\n'.join(env)+'\n')
            compose=provider_compose.read_text();assert compose.count('  api:\n')==1
            api=compose.split('  api:\n',1)[1].split('\n  worker:',1)[0]
            assert 'group_add:' in api and '/var/run/docker.sock:/var/run/docker.sock:ro' in api and '/run/agentone-vm:/run/agentone-vm:ro' in api
            import yaml
            compose_config=yaml.safe_load(provider_compose.read_text())
            for spec in compose_config['services'].values():
                spec['environment']=dict(spec.get('environment',{}))
                spec['volumes']=list(spec.get('volumes',[]))
                spec['environment']['PROVIDER_RUNTIME_CONFIGURATION']='/run/secrets/runtime-v03.json'
                spec['environment']['PROVIDER_MEMORY_LEDGER']='/run/memory-governance/ledger'
                spec['volumes'] += ['/etc/agent-one-lab/runtime-v03.json:/run/secrets/runtime-v03.json:ro','/var/lib/agent-one-memory-governance:/run/memory-governance']
            provider_compose.write_text(yaml.safe_dump(compose_config,sort_keys=False))
            install_runtime(source,images['provider'],directory,report)
            text=console_compose.read_text();assert text.count(oldimages['console'])==1;console_compose.write_text(text.replace(oldimages['console'],images['console']))
            dropin.parent.mkdir(exist_ok=True);dropin.write_text('[Service]\nWorkingDirectory='+str(source)+'\n')
            run(['systemctl','daemon-reload']);run(['systemctl','restart','agentone-vm-broker'])
            with (directory/'live-migration.log').open('w') as log:run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--mount','type=bind,src='+str(LIVE)+',dst=/data',images['provider'],'python','-c','from provider.db import Store;Store().init()'],stdout=log,stderr=subprocess.STDOUT,timeout=60)
            seed_deletions(images['provider'],directory,report)
            run(['systemctl','start','agentone-provider-lab']);report['health']=check_health(revision)
            with (directory/'live-smoke.log').open('w') as log:run(['docker','exec','agentone-provider-lab-api-1','python','-m','validation.v03_release_smoke','--owner',validation_owner],stdout=log,stderr=subprocess.STDOUT,timeout=1000)
            report['live_smoke']=json.loads((directory/'live-smoke.log').read_text());assert report['live_smoke']['passed']
            verify_restore(images['provider'],directory,report)
            restart_acceptance(images['provider'],revision,directory,report)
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
            report['health']=check_health(revision);report['services']={u:run(['systemctl','is-active',u],capture_output=True).stdout.strip() for u in UNITS+['agentone-vm-broker','agentone-mcp-docs']}
            report['complete']=True;private_json(PRIVATE/'v03-active-release.json',report)
        except Exception as error:
            report['error_type']=type(error).__name__
            report['error_frames']=[{'file':Path(f.filename).name,'line':f.lineno} for f in traceback.extract_tb(error.__traceback__)[-4:]]
            if stopped and not admission_open:
                run(['systemctl','stop','agentone-console-lab'])
            report['recovery_action']='Keep latest database, independent ledger and runtime; Console closed before admission; fix forward without old DB overwrite'

        finally:
            (directory/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))
        raise SystemExit(not report['complete'])

def install_runtime(source,image,directory,report):
    import ssl,socket
    governance=Path('/var/lib/agent-one-memory-governance');governance.mkdir(mode=0o700,exist_ok=True);os.chown(governance,10001,10001)
    ledger=governance/'ledger'
    if not ledger.exists():
        run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--mount','type=bind,src='+str(governance)+',dst=/run/memory-governance',image,'python','-m','validation.v03_memory_restore','--initialize-ledger','/run/memory-governance/ledger'],capture_output=True)
    pki=PRIVATE/'mcp-v03';pki.mkdir(mode=0o750,exist_ok=True);os.chown(pki,0,10001);pki.chmod(0o750)
    if not (pki/'server.pem').exists():
        with (directory/'tls-provision.log').open('w') as log:
            def openssl(*args):run(['openssl',*args],stdout=log,stderr=subprocess.STDOUT)
            openssl('req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(pki/'ca.key'),'-out',str(pki/'ca.pem'),'-days','3650','-subj','/CN=AgentOne local MCP CA','-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign','-addext','subjectKeyIdentifier=hash')
            openssl('req','-newkey','rsa:2048','-nodes','-keyout',str(pki/'server.key'),'-out',str(pki/'server.csr'),'-subj','/CN=AgentOne MCP')
            (pki/'extensions').write_text('subjectAltName=IP:127.0.0.1\nbasicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature,keyEncipherment\nauthorityKeyIdentifier=keyid,issuer\nsubjectKeyIdentifier=hash\n')
            openssl('x509','-req','-in',str(pki/'server.csr'),'-CA',str(pki/'ca.pem'),'-CAkey',str(pki/'ca.key'),'-CAcreateserial','-out',str(pki/'server.pem'),'-days','365','-extfile',str(pki/'extensions'))
    for path in pki.iterdir():os.chown(path,0,10001);path.chmod(0o600 if path.name=='ca.key' else 0o640)
    runtime_path=PRIVATE/'runtime-v03.json'
    token=json.loads(runtime_path.read_text())['remote']['token'] if runtime_path.exists() else secrets.token_urlsafe(32)
    private_json(runtime_path,{'version':1,'enabled':['browser','code_execution','mcp_remote','memory_longterm'],
        'remote':{'url':'https://127.0.0.1:18781/mcp','token':token,'ca_pem':(pki/'ca.pem').read_text()}})
    profile_program="import json;from provider.infra_configuration import catalog;print(json.dumps({p['runtime_kind']:{k:p[k] for k in ('runtime_kind','cpu','memory_mb','network_policy','profile_ref')} for p in catalog()['profiles'] if p['purpose']=='agent'}))"
    profiles=json.loads(run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001',image,'python','-c',profile_program],capture_output=True).stdout)
    private_json(PRIVATE/'mcp-service-v03.json',{'port':18781,'token':token,'cert':'/run/mcp-v03/server.pem','key':'/run/mcp-v03/server.key','profiles':profiles})
    policy=Path('/etc/apparmor.d/agentone-browser-v1');shutil.copy2(source/'deploy/v03/browser.apparmor',policy);policy.chmod(0o644)
    run(['apparmor_parser','-r',str(policy)],capture_output=True)
    unit='''[Unit]
Description=Agent One fixed read-only TLS MCP service
After=docker.service network.target
Requires=docker.service

[Service]
Restart=always
RestartSec=3
ExecStartPre=-/usr/bin/docker rm -f agentone-mcp-docs
ExecStart=/usr/bin/docker run --rm --name agentone-mcp-docs --network host --read-only --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges --memory 192m --pids-limit 96 --tmpfs /tmp:size=32m --workdir /app -e AGENTONE_MCP_CONFIG=/run/secrets/mcp-service.json --mount type=bind,src=/etc/agent-one-lab/mcp-service-v03.json,dst=/run/secrets/mcp-service.json,readonly --mount type=bind,src=/etc/agent-one-lab/mcp-v03,dst=/run/mcp-v03,readonly IMAGE /opt/mcp-venv/bin/python -B -m provider.mcp_docs_service
ExecStop=/usr/bin/docker stop -t 10 agentone-mcp-docs
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
'''.replace('IMAGE',image)
    Path('/etc/systemd/system/agentone-mcp-docs.service').write_text(unit)
    run(['systemctl','daemon-reload']);run(['systemctl','enable','--now','agentone-mcp-docs'],capture_output=True)
    context=ssl.create_default_context(cadata=(pki/'ca.pem').read_text())
    for _ in range(60):
        try:
            with socket.create_connection(('127.0.0.1',18781),timeout=1) as raw:
                with context.wrap_socket(raw,server_hostname='127.0.0.1'):pass
            break
        except OSError:time.sleep(.5)
    else:raise RuntimeError('Fixed TLS MCP service unhealthy')
    report['independent_ledger_directory']=str(governance);report['browser_policy_persistent']=True;report['fixed_mcp_tls_verified']=True


def seed_deletions(image,directory,report):
    with (directory/'deletion-adoption.log').open('w') as log:
        run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--mount','type=bind,src='+str(LIVE)+',dst=/data',
            '--mount','type=bind,src=/var/lib/agent-one-memory-governance,dst=/run/memory-governance','-e','PROVIDER_MEMORY_LEDGER=/run/memory-governance/ledger',
            image,'python','-m','validation.v03_memory_restore','--data','/data','--seed-existing-deletions'],stdout=log,stderr=subprocess.STDOUT)
    report['deletion_adoption']=json.loads((directory/'deletion-adoption.log').read_text())


def restart_acceptance(image,revision,directory,report):
    idle()
    run(['systemctl','stop','agentone-mcp-docs'])
    try:
        run(['systemctl','restart','agentone-provider-lab'])
        check_health(revision);report['worker_boots_with_remote_service_down']=True
    finally:run(['systemctl','start','agentone-mcp-docs'])
    with (directory/'release-recovery.log').open('w') as log:
        run(['docker','exec','agentone-provider-lab-api-1','python','-m','validation.v03_release_recovery'],stdout=log,stderr=subprocess.STDOUT,timeout=90)
    report['restart_recovery']=json.loads((directory/'release-recovery.log').read_text());assert report['restart_recovery']['passed']


def verify_restore(image,directory,report):
    source=(LIVE/report['live_smoke']['pre_forget_snapshot']).resolve()
    assert source.parent==LIVE/'release-acceptance' and source.is_file() and not source.is_symlink()
    restore=directory/'forget-restore';restore.mkdir(mode=0o700)
    shutil.move(source,restore/'provider.sqlite3')
    ledger=Path('/var/lib/agent-one-memory-governance/ledger')
    journal=directory/'latest-forget-journal';shutil.copytree(ledger,journal)
    checkpoint=directory/'trusted-latest-head.json';shutil.copy2(ledger/'head.json',checkpoint)
    for path in [restore,journal,checkpoint,*restore.rglob('*'),*journal.rglob('*')]:os.chown(path,10001,10001,follow_symlinks=False)
    with (directory/'forget-restore.log').open('w') as log:
        run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--mount','type=bind,src='+str(restore)+',dst=/data',
            '--mount','type=bind,src='+str(journal)+',dst=/journal','--mount','type=bind,src='+str(checkpoint)+',dst=/trusted-head.json,readonly','-e','PROVIDER_MEMORY_LEDGER=/journal',
            image,'python','-m','validation.v03_memory_restore','--data','/data','--expected-head','/trusted-head.json'],stdout=log,stderr=subprocess.STDOUT)
    value=json.loads((directory/'forget-restore.log').read_text());assert value['passed'] and value['first_replay_applied']>=1 and value['repeat_replay_applied']==0
    with contextlib.closing(sqlite3.connect(restore/'provider.sqlite3')) as con:
        rows=con.execute("SELECT r.state,r.value_json,r.revision FROM long_memory_records r JOIN long_memory_namespaces n ON n.id=r.namespace_id WHERE n.owner=? AND r.key='combined_proof'",(report['stage_validation_owner'],)).fetchall()
        assert rows==[('DELETED',None,2)]
    report['real_pre_delete_snapshot_restore']=value|{'synthetic_deleted_value_not_resurrected':True,'production_database_overwritten':False}

if __name__=='__main__':main()
