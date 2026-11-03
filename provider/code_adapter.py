"""Offline one-shot code candidate; not enabled in the production catalog."""
import base64
import contextlib
import fcntl
import hashlib
import json
import os
import time
from pathlib import Path

from .adapter import IMAGE, LABEL, SCOPE
from .code_runtime import RUN, READ

PROFILE={'runtime_kind':'container','purpose':'code','image_digest':IMAGE.rsplit('@',1)[1],
         'profile_ref':'code-python-offline-v1','network_policy':'none','cpu':1,'memory_mb':512}


def validate_source(source):
    if type(source) is not str or not source.strip() or len(source.encode('utf-8'))>8192 or '\x00' in source:
        raise ValueError('Code source must contain 1..8192 UTF-8 bytes without NUL')
    return base64.b64encode(source.encode('utf-8')).decode()


class CodeAdapter:
    def __init__(self,root,client=None):
        import docker
        self.docker=docker
        self.client=client or docker.from_env(timeout=15)
        self.root=Path(root)/'code-operations'
        self.root.mkdir(mode=0o700,parents=True,exist_ok=True)

    @property
    def implementation_sha256(self):
        return 'sha256:'+hashlib.sha256(Path(__file__).read_bytes()+RUN.encode()+READ.encode()+IMAGE.encode()).hexdigest()

    def path(self,row,suffix):
        return self.root/(hashlib.sha256(row['id'].encode()).hexdigest()+suffix)

    @contextlib.contextmanager
    def operation_lock(self,row):
        with self.path(row,'.lock').open('a') as stream:
            fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield

    def owned(self,row):
        try:container=self.client.containers.get(row['instance_name'])
        except self.docker.errors.NotFound:return None
        expected={LABEL:SCOPE,'agentone.lease':row['id'],'agentone.execution':row['execution_id'],'agentone.purpose':'code'}
        if any(container.labels.get(k)!=v for k,v in expected.items()) or row.get('backend_instance_id') and container.id!=row['backend_instance_id']:
            raise ValueError('Code instance ownership mismatch')
        return container

    def create(self,row):
        if row.get('purpose')!='code' or row.get('runtime_kind')!='container' or any(row.get('template',{}).get(k)!=v for k,v in PROFILE.items()):
            raise ValueError('Code candidate template mismatch')
        with self.operation_lock(row):
            if self.owned(row) is not None or self.path(row,'.intent').exists():
                raise ValueError('Reconcile the existing code environment; do not recreate')
            self.client.images.get(IMAGE)
            container=self.client.containers.create(IMAGE,name=row['instance_name'],entrypoint=['sleep','600'],command=[],
                labels={LABEL:SCOPE,'agentone.managed':'true','agentone.lease':row['id'],'agentone.execution':row['execution_id'],'agentone.purpose':'code'},
                user='65532:65532',network_mode='none',read_only=True,cap_drop=['ALL'],security_opt=['no-new-privileges:true'],
                nano_cpus=1000000000,mem_limit='512m',memswap_limit='512m',pids_limit=64,
                tmpfs={'/workspace':'rw,nosuid,nodev,noexec,size=16m,mode=1777','/tmp':'rw,nosuid,nodev,noexec,size=16m,mode=1777'},
                working_dir='/workspace',environment={'HOME':'/tmp'},log_config=self.docker.types.LogConfig(type='none'))
            container.start()
            container.reload()
            if container.status!='running':raise ValueError('Code environment failed to start')
            return {'backend_instance_id':container.id}

    def destroy(self,row):
        container=self.owned(row)
        observed=container is not None
        if observed:
            try:container.remove(force=True)
            except self.docker.errors.APIError:
                if self.owned(row) is not None:raise
        absent=self.owned(row) is None
        return {'absent':absent,'creation_settled':absent and (observed or bool(row.get('backend_instance_id')))}

    def reconcile_and_destroy(self,row):
        try:
            with self.operation_lock(row):return self.destroy(row)
        except BlockingIOError:return {'absent':False,'creation_settled':False}

    def execute(self,row,source,*,timeout_seconds=10,check=lambda:None):
        encoded=validate_source(source)
        if type(timeout_seconds) is not int or not 1<=timeout_seconds<=10:raise ValueError('Code timeout must be 1..10 seconds')
        with self.operation_lock(row):
            check()
            container=self.owned(row)
            if container is None:raise ValueError('Code environment is unavailable')
            # Persist before any submission. A crash/unknown API result never permits reissue.
            with self.path(row,'.intent').open('x') as stream:
                os.chmod(stream.fileno(),0o600)
                stream.write('submitted\n');stream.flush();os.fsync(stream.fileno())
            directory=os.open(self.root,os.O_RDONLY|os.O_DIRECTORY)
            try:os.fsync(directory)
            finally:os.close(directory)
            try:
                job=self.client.api.exec_create(container.id,['python3','-I','-B','-c',RUN,encoded],stdout=False,stderr=False)
                self.client.api.exec_start(job['Id'],detach=True)
                deadline=time.monotonic()+timeout_seconds
                while True:
                    check()
                    state=self.client.api.exec_inspect(job['Id'])
                    if state.get('Running') is False:
                        exit_code=state.get('ExitCode')
                        if type(exit_code) is not int or not 0<=exit_code<=255:raise ValueError('Invalid code completion state')
                        result=container.exec_run(['python3','-I','-B','-c',READ])
                        if result.exit_code or len(result.output)>6000:raise ValueError('Code output unavailable')
                        output=json.loads(result.output)
                        if type(output) is not dict or set(output)!={'data','truncated'} or type(output['truncated']) is not bool or type(output['data']) is not str:
                            raise ValueError('Invalid code output')
                        data=base64.b64decode(output['data'],validate=True)
                        if len(data)>4096:raise ValueError('Code output exceeds limit')
                        response={'status':'completed','exit_code':exit_code,'text':data.decode('utf-8',errors='replace'),'truncated':output['truncated']}
                        break
                    if time.monotonic()>=deadline:
                        response={'status':'timeout','exit_code':None,'text':'','truncated':False};break
                    time.sleep(.05)
            finally:
                # Whole-container removal covers escaped/reparented child processes too.
                receipt=self.destroy(row)
                if not receipt['absent'] or not receipt['creation_settled']:raise ValueError('Code cleanup is unresolved')
            return response
