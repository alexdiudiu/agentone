"""Root-only controlled rehearsal. Latest backup, isolated data, real VM, restore services."""
import argparse
import fcntl
import http.client
import socket
import signal
import json
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import time
import hashlib
import re

LIVE=Path('/var/lib/agent-one-lab')
ROOT=Path('/opt/agent-one-lab')
UNITS=['agentone-console-lab.service','agentone-provider-lab.service']

def run(args,**kwargs):
    return subprocess.run(args,check=True,text=True,**kwargs)

def idle():
    con=sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)
    try:
        assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
        assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0
    finally:con.close()

def broker_idle():
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as connection:
        connection.settimeout(10);connection.connect('/run/agentone-vm/broker.sock')
        body=b'{"op":"list"}'
        connection.sendall(b'POST /op HTTP/1.1\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: '+str(len(body)).encode()+b'\r\nConnection: close\r\n\r\n'+body)
        response=http.client.HTTPResponse(connection);response.begin()
        value=json.loads(response.read(65536))
        assert value['ok'] and value['result']==[]

def interrupted(signum,frame):
    raise RuntimeError('Rehearsal interrupted')

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--image',required=True);parser.add_argument('--validation',choices=['vm','model','standard','integration'],default='vm');args=parser.parse_args()
    os.umask(0o077)
    for signum in (signal.SIGHUP,signal.SIGTERM,signal.SIGINT):signal.signal(signum,interrupted)
    with open('/run/agentone-v02-rehearsal.lock','w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        image=run(['docker','image','inspect',args.image,'--format','{{.Id}}'],capture_output=True).stdout.strip()
        assert image.startswith('sha256:')
        assert shutil.disk_usage(ROOT).free>2*1024**3
        idle();broker_idle()
        previous={unit:subprocess.run(['systemctl','is-active','--quiet',unit]).returncode==0 for unit in UNITS}
        run_id=time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3)
        stage={'vm':'v22c1','model':'v22c2','standard':'v23','integration':'v25'}[args.validation]
        directory=ROOT/'rehearsals'/(stage+'-'+run_id);directory.mkdir(parents=True,exist_ok=False)
        backup=directory/'backup';backup.mkdir()
        data=directory/'candidate-data';data.mkdir();os.chown(data,10001,10001)
        name='agentone-'+stage+'-'+run_id
        model=args.validation in ('model','standard');integration=args.validation=='integration'
        module='validation.v02_remote_'+args.validation
        result_file={'vm':'v22c1-vm.json','model':'v22c2-model.json','standard':'v23-standard.json','integration':'v25-integration.json'}[args.validation]
        docker=['docker','run','--rm','--name',name,'--network','host' if model or integration else 'none','--read-only','--user','10001:10001',
            '--cap-drop','ALL','--security-opt','no-new-privileges','--memory','256m','--cpus','1','--pids-limit','64',
            '--tmpfs','/tmp:size=16m','-e','PROVIDER_DISABLED_BACKENDS=' if integration else 'PROVIDER_DISABLED_BACKENDS=container,microvm',
            '-v',str(data)+':/data','-v','/run/agentone-vm:/run/agentone-vm:ro']
        if model:docker+=['-v','/etc/agent-one-lab/model.json:/run/secrets/model.json:ro']
        public={'run_id':run_id,'validation':args.validation,'candidate_image_id':image,'services_restored':False,'production_data_modified':False}
        stopped=False;candidate_started=False;clean=True
        try:
            smoke="import ast;from pathlib import Path;from provider.conversation_api import make_router;from provider.worker import Worker;[ast.parse(Path(p).read_text()) for p in ['/app/examples/conversation_csv/agent.py','/app/provider/conversation_runner.py','/app/provider/conversation_protocol.py']]"
            if model:smoke+=";from provider.model_protocol_v2 import validate;[ast.parse(Path(p).read_text()) for p in ['/app/examples/model_csv/agent.py','/app/provider/model_bridge_v2.py','/app/validation/v02_remote_model.py']]"
            with (directory/'image-smoke.log').open('w') as log:
                run(['docker','run','--rm','--network','none','--read-only','--user','10001:10001',image,'python','-c',smoke],stdout=log,stderr=subprocess.STDOUT,timeout=30)
            public['nonroot_image_smoke_passed']=True
            stopped=True
            for unit in UNITS:
                if previous[unit]:run(['systemctl','stop',unit])
            idle();broker_idle()
            shutil.copytree(LIVE,backup/'data')
            shutil.copytree('/etc/agent-one-lab',backup/'private')
            deployment=backup/'deployment';deployment.mkdir()
            for source,label in [(ROOT/'deploy/p1/.env','provider.env'),(ROOT/'deploy/p1/compose.yaml','provider-compose.yaml'),(ROOT/'deploy/p5a1/compose.yaml','console-compose.yaml')]:
                if source.exists():shutil.copy2(source,deployment/label)
            source=sqlite3.connect('file:'+str(LIVE/'provider.sqlite3')+'?mode=ro',uri=True)
            target=sqlite3.connect(backup/'provider-consistent.sqlite3')
            source.backup(target);assert target.execute('PRAGMA quick_check').fetchone()[0]=='ok'
            target.close();source.close()
            public['consistent_backup_created']=True
            if integration:
                migration=directory/'migration-copy';shutil.copytree(backup/'data',migration)
                shutil.copy2(backup/'provider-consistent.sqlite3',migration/'provider.sqlite3')
                for suffix in ('-wal','-shm'):(migration/('provider.sqlite3'+suffix)).unlink(missing_ok=True)
                for path in [migration,*migration.rglob('*')]:os.chown(path,10001,10001,follow_symlinks=False)
                with (directory/'migration.log').open('w') as log:
                    run(['docker','run','--rm','--network','none','--user','10001:10001','--read-only','-v',str(migration)+':/data',image,'python','-m','validation.v02_remote_migration'],stdout=log,stderr=subprocess.STDOUT,timeout=60)
                public['migration']=json.loads((migration/'migration-result.json').read_text())
                with (directory/'prepare.log').open('w') as log:run(docker+[image,'python','-m',module,'--prepare'],stdout=log,stderr=subprocess.STDOUT,timeout=60)
                prepared=json.loads((data/'integration-prepare.json').read_text())
                expected=hashlib.sha256((Path(__file__).resolve().parents[2]/'examples/conversation_csv/agent.py').read_bytes()).hexdigest()
                assert prepared['owner']=='v02-runtime-check' and prepared['source_sha256']==expected and prepared['dependency_profile']=='stdlib-v1' and prepared['dependency_sha256'] is None and re.fullmatch(r'av-[a-f0-9]{32}',prepared['version_id'])
                trust=directory/'trust';trust.mkdir();os.chown(trust,0,10001);trust.chmod(0o750)
                entry={k:prepared[k] for k in ('owner','version_id','source_sha256','dependency_profile','dependency_sha256')}|{'approval_id':'v02-reviewed-reference'}
                catalog=trust/'catalog.json';catalog.write_text(json.dumps({'version':1,'approvals':[entry]}));os.chown(catalog,0,10001);catalog.chmod(0o440)
                docker+=['--group-add',str(os.stat('/var/run/docker.sock').st_gid),'-v','/var/run/docker.sock:/var/run/docker.sock','-v',str(trust)+':/run/container-trust:ro']
            with (directory/'candidate.log').open('w') as log:
                candidate_started=True
                run(docker+[image,'python','-m',module],stdout=log,stderr=subprocess.STDOUT,timeout=900)
            public.update(json.loads((data/result_file).read_text()))
        finally:
            if candidate_started:
                subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                recovery="from provider.db import Store;from provider.worker import Worker;from provider.vm import VMAdapter;s=Store();s.init();a=VMAdapter();Worker(s,{'vm':a}).recover();assert not s.query(\"SELECT * FROM runtime_leases WHERE state!='RELEASED'\");assert not a.list_managed()"
                if integration:recovery="from provider.db import Store;from provider.worker import Worker;from provider.vm import VMAdapter;from provider.adapter import DockerAdapter;from provider.cube import CubeAdapter;s=Store();s.init();a={'vm':VMAdapter(),'container':DockerAdapter(),'microvm':CubeAdapter()};Worker(s,a).recover();assert not s.query(\"SELECT * FROM runtime_leases WHERE state!='RELEASED'\");assert all(not x.list_managed() for x in a.values())"
                try:
                    with (directory/'cleanup.log').open('w') as log:
                        result=subprocess.run(docker+[image,'python','-c',recovery],text=True,stdout=log,stderr=subprocess.STDOUT,timeout=120)
                        clean=result.returncode==0
                except Exception as error:
                    clean=False;public['cleanup_error']=type(error).__name__
            public['candidate_cleaned']=clean
            if stopped and clean:
                for unit in reversed(UNITS):
                    if previous[unit]:run(['systemctl','start',unit])
            if clean:
                public['services_restored']=all(subprocess.run(['systemctl','is-active','--quiet',u]).returncode==0 for u in UNITS if previous[u])
            (directory/'public-result.json').write_text(json.dumps(public,ensure_ascii=False,indent=2)+'\n')
            print(json.dumps({'public_result':str(directory/'public-result.json'),'services_restored':public['services_restored'],'candidate_cleaned':clean}))
            if not clean:raise RuntimeError('Candidate cleanup failed; production remains stopped pending recovery')

if __name__=='__main__':main()
