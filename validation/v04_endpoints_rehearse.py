"""Server orchestration: private copies and serial resource use, production resume gate."""
import fcntl,hashlib,json,os,secrets,shutil,signal,sqlite3,subprocess,threading,time
from pathlib import Path


def run(args,**kwargs):return subprocess.run(args,check=True,text=True,**kwargs)
def idle():
    with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
        assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0
        for table in ['runtime_leases','capability_resource_leases']:
            assert con.execute('SELECT count(*) FROM '+table+" WHERE state!='RELEASED'").fetchone()[0]==0

def main():
    os.umask(0o077)
    def interrupt(*_):raise RuntimeError('Candidate interrupted')
    for signum in [signal.SIGHUP,signal.SIGINT,signal.SIGTERM]:signal.signal(signum,interrupt)
    source=Path(__file__).resolve().parents[1];worker='agentone-provider-lab-worker-1'
    report={'scope':'isolated V4-2C candidate; no production cutover','production_database_read_only':True}
    with open('/run/agentone-v03-rehearsal.lock','a') as lock,open('/run/agentone-v02-rehearsal.lock','a') as legacy:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB);fcntl.flock(legacy,fcntl.LOCK_EX|fcntl.LOCK_NB);idle()
        state=json.loads(run(['docker','inspect','--format','{{json .State}}',worker],capture_output=True).stdout)
        assert state['Running'] and not state['Paused']
        image=run(['docker','inspect','--format','{{.Image}}',worker],capture_output=True).stdout.strip()
        directory=Path('/opt/agent-one-lab/rehearsals')/('v42c-'+time.strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3));directory.mkdir(mode=0o700)
        data=directory/'data';migration=directory/'migration'
        for folder in [data,migration]:folder.mkdir(mode=0o700);os.chown(folder,10001,10001)
        socket_dir=directory/'broker';socket_dir.mkdir(mode=0o750);socket_dir.chmod(0o750);os.chown(socket_dir,0,10001)
        report.update(server_private_directory=str(directory),dependency_image_id=image)
        paused=False;server=None;thread=None;clean=False
        gid=os.stat('/var/run/docker.sock').st_gid
        base=['docker','run','--rm','--network','host','--read-only','--workdir','/candidate','--user','10001:10001','--group-add',str(gid),'--cap-drop','ALL','--security-opt','no-new-privileges','--memory','384m','--cpus','1','--pids-limit','128','--tmpfs','/tmp:size=32m','-e','PYTHONPATH=/candidate','-e','PROVIDER_DATA=/data','--mount','type=bind,src='+str(source)+',dst=/candidate,readonly']
        def candidate(folder,module,label,*args):
            name=directory.name+'-'+label;command=base+['--name',name,'--mount','type=bind,src='+str(folder)+',dst=/data']
            if folder==data:
                command+=['--mount','type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,readonly','--mount','type=bind,src='+str(socket_dir)+',dst=/run/agentone-vm,readonly']
                if label=='endpoints':command+=['--mount','type=bind,src=/etc/agent-one-lab/model.json,dst=/run/secrets/model.json,readonly']
            with (directory/(label+'.log')).open('w') as log:
                try:run(command+[image,'python','-B','-m',module,*args],stdout=log,stderr=subprocess.STDOUT,timeout=1800)
                except BaseException:
                    subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);raise
        try:
            run(['docker','pause',worker],capture_output=True);paused=True;idle()
            from vm_broker import __main__ as broker
            from vm_broker.manager import Manager
            broker.manager=Manager();assert broker.manager.list_managed()==[]
            server=broker.Server(str(socket_dir/'broker.sock'),broker.Handler);os.chown(socket_dir/'broker.sock',0,10001);(socket_dir/'broker.sock').chmod(0o660)
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
            with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as live,sqlite3.connect(migration/'provider.sqlite3') as copy:
                live.backup(copy);assert copy.execute('PRAGMA quick_check').fetchone()[0]=='ok'
            artifacts=Path('/var/lib/agent-one-lab/artifacts')
            if artifacts.exists():shutil.copytree(artifacts,migration/'artifacts',symlinks=True)
            for path in migration.rglob('*'):os.chown(path,10001,10001,follow_symlinks=False)
            candidate(migration,'validation.v03_candidate_migration','migration')
            report['migration']=json.loads((migration/'migration-result.json').read_text());assert report['migration']['to_schema']==20
            candidate(data,'validation.v04_candidate_endpoints','endpoints')
            report['endpoints']=json.loads((data/'endpoint-result.json').read_text())
            candidate(data,'validation.v04_candidate_endpoints','fresh-recovery','--recover')
            report['fresh_process_recovery']=json.loads((data/'endpoint-recovery.json').read_text());clean=True
        except BaseException as error:
            report['error_kind']=type(error).__name__
            if server is not None and (data/'provider.sqlite3').exists():
                try:
                    candidate(data,'validation.v04_candidate_endpoints','failure-recovery','--recover')
                    report['failure_recovery']=json.loads((data/'endpoint-recovery.json').read_text());clean=True
                except BaseException:report['failure_recovery']={'passed':False}
            else:clean=True
        finally:
            if server is not None:server.shutdown();server.server_close();thread.join(3)
            if paused and clean:run(['docker','unpause',worker],capture_output=True)
            report['production_worker_paused_after']=json.loads(run(['docker','inspect','--format','{{json .State}}',worker],capture_output=True).stdout)['Paused']
            report['production_services']={name:subprocess.run(['systemctl','is-active',name],capture_output=True,text=True).stdout.strip() for name in ['agentone-console-lab','agentone-provider-lab','agentone-vm-broker']}
            with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:report['production_schema_after']=con.execute('SELECT max(version) FROM schema_version').fetchone()[0]
            report['passed']=bool(report.get('endpoints',{}).get('passed') and report.get('fresh_process_recovery',{}).get('passed') and not report['production_worker_paused_after'] and report['production_schema_after']==18 and all(s=='active' for s in report['production_services'].values()))
            (directory/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))
if __name__=='__main__':main()
