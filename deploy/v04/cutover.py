"""Reviewed candidate cutover. Never restore an old DB or relax sandbox protections."""
import argparse,contextlib,fcntl,hashlib,json,os,secrets,shutil,sqlite3,subprocess,time,traceback
from collections import Counter
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler,HTTPCookieProcessor
from urllib.error import HTTPError
from http.cookiejar import CookieJar

ROOT=Path('/opt/agent-one-lab');LIVE=Path('/var/lib/agent-one-lab');PRIVATE=Path('/etc/agent-one-lab');IDENTITY=Path('/var/lib/agent-one-console-v02')
VERSION='0.4.0-rc.1'
UNITS=['agentone-console-lab','agentone-provider-lab']

def run(args,**kw):
    if 'stdout' not in kw:kw.setdefault('capture_output',True)
    return subprocess.run(args,check=True,text=True,timeout=kw.pop('timeout',120),**kw)

def private_json(path,value):
    path.write_text(json.dumps(value,indent=2)+'\n');os.chown(path,0,10001);path.chmod(0o640)

def idle():
    with contextlib.closing(sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)) as c:
        assert c.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0,'Active or queued work'
        for t in ['runtime_leases','capability_resource_leases']:assert c.execute('SELECT count(*) FROM '+t+" WHERE state!='RELEASED'").fetchone()[0]==0,'Unreleased resources'

def health(revision,version=VERSION):
    http=build_opener(ProxyHandler({}))
    for _ in range(80):
        try:
            with http.open('http://127.0.0.1:18100/health',timeout=2) as r:result=json.load(r)
            assert result['revision']==revision and result['product_version']==version and result['status']=='ok' and result['worker_heartbeat_age']<15
            return {k:result.get(k) for k in ['status','revision','product_version','worker_heartbeat_age']}
        except (OSError,AssertionError,KeyError,TypeError):time.sleep(.5)
    raise RuntimeError('Provider health check failed')

def console_check():
    url='http://192.168.12.215:18180';http=build_opener(ProxyHandler({}))
    for _ in range(80):
        try:
            with http.open(url+'/console/v2/',timeout=2) as r:assert ('v'+VERSION) in r.read().decode()
            break
        except (OSError,AssertionError):time.sleep(.5)
    else:raise RuntimeError('Console HTTP readiness check failed')
    for asset in ['app.js','harness.js','skills.js','knowledge.js','business.js','runtime_relations.js','deployments.js']:
        with http.open(url+'/console/v2/static/'+asset,timeout=5) as r:assert r.status==200
    delivery=json.loads((PRIVATE/'v02-accounts-delivery.json').read_text())
    report={}
    for name in ['developer','reviewer']:
        account=next(a for a in delivery['accounts'] if a['username']==name)
        client=build_opener(ProxyHandler({}),HTTPCookieProcessor(CookieJar()))
        req=Request(url+'/console/v2/api/login',data=json.dumps({'username':name,'password':account['password']}).encode(),headers={'Content-Type':'application/json','Origin':url})
        with client.open(req,timeout=8) as response:login=json.load(response)
        assert login['user']['role']==('admin' if name=='reviewer' else 'developer')
        for path in ['skills','knowledge','deployments','harness-definitions']:
            with client.open(url+'/console/v2/api/conversation/'+path,timeout=10) as response:assert isinstance(json.load(response),list)
        try:
            with client.open(url+'/console/v2/api/platform/providers',timeout=10) as response:assert name=='reviewer' and isinstance(json.load(response),list)
        except HTTPError as error:assert name=='developer' and error.code==403
        req=Request(url+'/console/v2/api/logout',data=b'{}',headers={'Content-Type':'application/json','Origin':url,'X-CSRF-Token':login['csrf']})
        with client.open(req,timeout=5) as response:assert response.status==200
        report[name]={'existing_login':True,'role_boundary':True,'resource_bff_reads':True}
    return {'roles':report,'static_assets':True,'http_only':True,'browser_visual_validation':'PENDING_ORIGIN_DENIED'}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--source',required=True);parser.add_argument('--candidate-with-pending-browser',action='store_true');parser.add_argument('--grant-author-resources',action='store_true');parser.add_argument('--expected-schema',type=int,choices=[18,22],default=18);args=parser.parse_args()
    assert os.geteuid()==0
    source=Path(args.source).resolve();manifest=json.loads((source/'RELEASE.json').read_text());os.umask(0o077)
    assert args.candidate_with_pending_browser,'Pending browser validation permits candidate mode only, not a final release'
    assert manifest['product_version']==VERSION and manifest['schema']==22 and manifest['gates']['engineering'] and manifest['gates']['isolated_dom'] and manifest['gates']['real_sdk'] and manifest['gates']['real_vm_model']
    for name,sha in manifest['source_sha256'].items():assert hashlib.sha256((source/name).read_bytes()).hexdigest()==sha
    revision='agentone-v'+VERSION+'-'+manifest['source_revision']
    with open('/run/agentone-v03-rehearsal.lock','a') as lock,open('/run/agentone-v02-rehearsal.lock','a') as legacy:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(legacy,fcntl.LOCK_EX|fcntl.LOCK_NB);idle()
        assert shutil.disk_usage(ROOT).free>4*1024**3
        for ref,expected in [('agentone-provider-lab-api-1',manifest['base_images']['provider']),('agentone-provider-lab-worker-1',manifest['base_images']['provider']),('agentone-console-lab-console-1',manifest['base_images']['console'])]:
            assert run(['docker','inspect','--format','{{.Image}}',ref]).stdout.strip()==expected,'Baseline image changed'
        run(['docker','exec','agentone-provider-lab-worker-1','python','-c','from provider.vm import VMAdapter;assert VMAdapter().list_managed()==[]'])
        with contextlib.closing(sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)) as c:assert c.execute('SELECT max(version) FROM schema_version').fetchone()[0]==args.expected_schema
        directory=ROOT/'releases'/('v04-rc1-'+time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3));directory.mkdir(mode=0o700)
        report={'complete':False,'revision':revision,'product_version':VERSION,'schema':22,'server_private_release_directory':str(directory),'production_database_overwritten':False,'browser_visual_validation':'PENDING_ORIGIN_DENIED_CANDIDATE_ONLY','new_production_model_calls':0}
        backup=directory/'backup';backup.mkdir(mode=0o700);report['backup']=str(backup)
        provider_compose=ROOT/'deploy/p1/compose.yaml';console_compose=ROOT/'deploy/p5a1/compose.yaml';env_file=ROOT/'deploy/p1/.env';runtime=PRIVATE/'runtime-v04.json'
        previous={p:p.read_bytes() if p.exists() else None for p in [provider_compose,console_compose,env_file,runtime,PRIVATE/'users.json']}
        import yaml
        original_provider=yaml.safe_load(provider_compose.read_text());original_console=yaml.safe_load(console_compose.read_text())
        assert set(original_provider['services'])=={'api','worker'} and set(original_console['services'])=={'console'},'Deployment topology changed'
        images={};stopped=False;opened=False;configuration_changed=False
        try:
            for kind in ['provider','console']:
                tag='agentone-'+kind+'-lab:v04rc1-'+manifest['source_revision']
                with (directory/(kind+'-build.log')).open('w') as log:
                    run(['docker','build','--pull=false','--network','none','--build-arg','BASE='+manifest['base_images'][kind],'-f',str(source/(kind.title()+'.Dockerfile')),'-t',tag,str(source)],stdout=log,stderr=subprocess.STDOUT,timeout=240)
                images[kind]=run(['docker','image','inspect',tag,'--format','{{.Id}}']).stdout.strip()
            report['images']=images
            for kind,code in [('provider','from provider.api import app;from provider.worker import Worker;assert app.version=="0.13.0"'),('console','from console.v2_app import create_app')]:
                run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--tmpfs','/data:uid=10001,gid=10001,mode=0700,size=16m',images[kind],'python','-c',code])
            idle();stopped=True
            run(['systemctl','stop','agentone-console-lab']);idle()
            run(['systemctl','stop','agentone-provider-lab']);idle()
            for path,label in [(LIVE,'data'),(PRIVATE,'private'),(IDENTITY,'identity')]:shutil.copytree(path,backup/label)
            for path,label in [(Path('/var/lib/agent-one-memory-governance'),'memory-ledger'),(Path('/var/lib/agent-one-knowledge-governance'),'knowledge-ledger')]:
                if path.exists():shutil.copytree(path,backup/label)
            for i,(path,raw) in enumerate(previous.items()):
                if raw is not None:(backup/('deployment-'+str(i))).write_bytes(raw)
            with contextlib.closing(sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)) as old,contextlib.closing(sqlite3.connect(backup/'provider-consistent.sqlite3')) as snapshot:
                old.backup(snapshot);assert snapshot.execute('PRAGMA quick_check').fetchone()[0]=='ok'
            report['database_backup_sha256']=hashlib.sha256((backup/'provider-consistent.sqlite3').read_bytes()).hexdigest()
            restore=directory/'restore-check';shutil.copytree(backup/'data',restore);shutil.copy2(backup/'provider-consistent.sqlite3',restore/'provider.sqlite3')
            for suffix in ['-wal','-shm']:(restore/('provider.sqlite3'+suffix)).unlink(missing_ok=True)
            for path in [restore,*restore.rglob('*')]:os.chown(path,10001,10001,follow_symlinks=False)
            run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','-e','PROVIDER_DATA=/data','--mount','type=bind,src='+str(restore)+',dst=/data',images['provider'],'python','-m','validation.v04_release_preflight'],timeout=120)
            report['restore_preflight']=json.loads((restore/'preflight-result.json').read_text());assert report['restore_preflight']['passed']
            governance=Path('/var/lib/agent-one-knowledge-governance');governance.mkdir(mode=0o700,exist_ok=True);os.chown(governance,10001,10001)
            init='from provider.memory_forget import ForgetLedger;from pathlib import Path;p=Path("/run/knowledge-governance/ledger");l=ForgetLedger(p) if p.exists() else ForgetLedger.initialize(p);l.read()'
            run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--mount','type=bind,src='+str(governance)+',dst=/run/knowledge-governance',images['provider'],'python','-c',init])
            configuration_changed=True
            config=json.loads((PRIVATE/'runtime-v03.json').read_text());config['enabled']=sorted(set(config['enabled'])|{'knowledge','mcp_business'})
            config['business']={'policy_id':'PUBLIC-TEST-POLICY','version':'1','limits_cents':{'hotel':50000,'meal':10000,'taxi':20000}};private_json(runtime,config)
            users=json.loads((PRIVATE/'users.json').read_text())
            with contextlib.closing(sqlite3.connect(backup/'provider-consistent.sqlite3')) as c:
                for owner,record in users.items():record['grants']=[r[0] for r in c.execute('SELECT permission FROM owner_grants WHERE owner=?',(owner,))]
            if args.grant_author_resources:
                for owner in ['v02-developer','v02-reviewer']:users[owner]['grants']=sorted(set(users[owner]['grants'])|{'capability:knowledge','capability:business_mcp'})
            private_json(PRIVATE/'users.json',users);report['explicit_author_resource_grants']=args.grant_author_resources
            compose=yaml.safe_load(provider_compose.read_text())
            for spec in compose['services'].values():
                spec['image']=images['provider'];spec.pop('build',None);spec['pull_policy']='never';spec['environment']=dict(spec.get('environment',{}));spec['environment']['PROVIDER_RUNTIME_CONFIGURATION']='/run/secrets/runtime-v04.json';spec['environment']['PROVIDER_KNOWLEDGE_LEDGER']='/run/knowledge-governance/ledger'
                spec['volumes']=list(spec.get('volumes',[]))+[str(runtime)+':/run/secrets/runtime-v04.json:ro',str(governance)+':/run/knowledge-governance']
            provider_compose.write_text(yaml.safe_dump(compose,sort_keys=False))
            env=[line for line in env_file.read_text().splitlines() if not line.startswith(('PROVIDER_IMAGE=','PROVIDER_REVISION='))]+['PROVIDER_IMAGE='+images['provider'],'PROVIDER_REVISION='+revision];env_file.write_text('\n'.join(env)+'\n')
            compose=yaml.safe_load(console_compose.read_text())
            for spec in compose['services'].values():spec['image']=images['console'];spec.pop('build',None);spec['pull_policy']='never'
            console_compose.write_text(yaml.safe_dump(compose,sort_keys=False))
            run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001','-e','PROVIDER_DATA=/data','--mount','type=bind,src='+str(LIVE)+',dst=/data',images['provider'],'python','-c','from provider.db import Store;Store().init()'])
            run(['systemctl','start','agentone-provider-lab']);report['health']=health(revision)
            http=build_opener(ProxyHandler({}));token=users['v02-reviewer']['token']
            with http.open(Request('http://127.0.0.1:18100/agentone/v3/platform/capability-services',headers={'Authorization':'Bearer '+token}),timeout=8) as response:services=json.load(response)
            for item in services:
                if item['id'] in ('knowledge','mcp_business'):
                    req=Request('http://127.0.0.1:18100/agentone/v3/platform/capability-services/'+item['id']+'/actions',data=json.dumps({'action':'verify','expected_revision':item['revision']}).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json','Idempotency-Key':'v04-'+manifest['source_revision']+'-'+item['id']})
                    with http.open(req,timeout=15) as response:assert json.load(response)['health']=='HEALTHY'
            with contextlib.closing(sqlite3.connect(backup/'provider-consistent.sqlite3')) as old,contextlib.closing(sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)) as current:
                names=[r[0] for r in old.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT IN ('schema_version','infra_registry_control')")]
                for table in names:
                    before=Counter(tuple(r) for r in old.execute('SELECT * FROM "'+table+'"'));after=Counter(tuple(r) for r in current.execute('SELECT * FROM "'+table+'"'));assert not before-after,'Legacy row changed: '+table
                assert current.execute('SELECT max(version) FROM schema_version').fetchone()[0]==22
                for path,sha in old.execute('SELECT path,sha256 FROM artifacts'):
                    assert not Path(path).is_absolute() and '..' not in Path(path).parts and hashlib.sha256((LIVE/path).read_bytes()).hexdigest()==sha
            with contextlib.closing(sqlite3.connect(backup/'identity/accounts.sqlite3')) as old,contextlib.closing(sqlite3.connect('file:'+str(IDENTITY/'accounts.sqlite3')+'?mode=ro',uri=True)) as current:assert old.execute('SELECT * FROM accounts ORDER BY id').fetchall()==current.execute('SELECT * FROM accounts ORDER BY id').fetchall()
            report['old_rows_artifacts_accounts_preserved']=True;idle();run(['systemctl','start','agentone-console-lab']);opened=True;report['console_http_smoke']=console_check();report['health']=health(revision)
            report['services']={u:run(['systemctl','is-active',u]).stdout.strip() for u in UNITS+['agentone-vm-broker','agentone-mcp-docs']};assert all(v=='active' for v in report['services'].values())
            report['complete']=True;private_json(PRIVATE/'v04-active-release.json',report)
        except BaseException as error:
            (directory/'private-error.log').write_text(traceback.format_exc());report['error_type']=type(error).__name__;report['error_frames']=[{'file':Path(f.filename).name,'line':f.lineno} for f in traceback.extract_tb(error.__traceback__)[-4:]]
            if stopped:
                run(['systemctl','stop','agentone-console-lab'])
                if not opened and not configuration_changed:
                    try:
                        run(['systemctl','start','agentone-provider-lab']);report['baseline_recovery_health']=health('agentone-v0.3.0-d643696cd031','0.3.0');run(['systemctl','start','agentone-console-lab']);report['baseline_configuration_restored']=True
                    except BaseException:report['baseline_configuration_restored']=False
                elif not opened:
                    try:
                        idle();run(['systemctl','stop','agentone-provider-lab'])
                        for path,raw in previous.items():
                            if raw is None:path.unlink(missing_ok=True)
                            else:path.write_bytes(raw)
                        run(['systemctl','start','agentone-provider-lab']);report['baseline_recovery_health']=health('agentone-v0.3.0-d643696cd031','0.3.0');run(['systemctl','start','agentone-console-lab']);report['baseline_configuration_restored']=True
                    except BaseException:report['baseline_configuration_restored']=False
                report['recovery_policy']='Latest database and deletion ledgers retained; no old database overwrite; Console remains closed if safe baseline recovery is unavailable'
        finally:
            (directory/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report))
        raise SystemExit(not report['complete'])

if __name__=='__main__':main()
