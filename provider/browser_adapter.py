"""Pinned offline Browser candidate. Not registered as a public capability."""
import contextlib
import fcntl
import hashlib
import json
import time
from pathlib import Path

from .adapter import LABEL, SCOPE
from .browser_runtime import COMMAND, SERVICE

IMAGE = 'docker.m.daocloud.io/selenium/standalone-chromium@sha256:3400b92f1cddb2dfaaf358654e8f7d83d7be45192fb73c5f28c25faa28d36504'
PROFILE = {'runtime_kind':'container','purpose':'browser','image_digest':IMAGE.rsplit('@',1)[1],
           'profile_ref':'browser-chromium-offline-v1','network_policy':'none','cpu':1,'memory_mb':768}
POLICY_ROOT = Path(__file__).resolve().parents[1]/'deploy/v03'
SECCOMP_SHA256 = 'cc3e61cabda6bbc1e53e54d27ba4d55a9d3be829b6dd1a596f4a7b31b1cc7849'


def security_options():
    raw=(POLICY_ROOT/'browser-seccomp.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=SECCOMP_SHA256:
        raise ValueError('Browser seccomp policy drift')
    profile=json.loads(raw)
    # Docker's default chroot rule depends on CAP_SYS_CHROOT, which we drop.
    # The browser needs chroot inside its new user namespace. Kernel permission
    # checks still deny it in the outer namespace; no container capability added.
    profile['syscalls'].append({'names':['chroot'],'action':'SCMP_ACT_ALLOW','args':[]})
    return ['no-new-privileges:true','apparmor=agentone-browser-v1','seccomp='+json.dumps(profile,separators=(',',':'))]


def sandbox_verified(inspection):
    arguments=inspection.get('version_page','')
    rows=dict(line.split('\t',1) for line in inspection.get('sandbox_page','').splitlines() if '\t' in line)
    return ('--no-sandbox' not in arguments and '--disable-namespace-sandbox' not in arguments and
            rows.get('PID namespaces')=='Yes' and rows.get('Seccomp-BPF sandbox')=='Yes' and
            rows.get('Layer 1 Sandbox') not in (None,'None'))


class BrowserAdapter:
    navigation_target = 'validation-catalog'
    def __init__(self, lock_root, client=None):
        import docker
        self.docker = docker
        self.client = client or docker.from_env(timeout=20)
        self.lock_root = Path(lock_root)/'browser-locks'
        self.lock_root.mkdir(mode=0o700,parents=True,exist_ok=True)

    @property
    def implementation_sha256(self):
        return 'sha256:'+hashlib.sha256(Path(__file__).read_bytes()+SERVICE.encode()+COMMAND.encode()+
                                      (POLICY_ROOT/'browser-seccomp.json').read_bytes()+(POLICY_ROOT/'browser.apparmor').read_bytes()).hexdigest()

    @contextlib.contextmanager
    def operation_lock(self, row):
        # Hash the host-owned id rather than treating it as a filesystem path.
        name=hashlib.sha256(row['id'].encode()).hexdigest()
        with (self.lock_root/name).open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield

    def owned(self, row):
        try:container=self.client.containers.get(row['instance_name'])
        except self.docker.errors.NotFound:return None
        expected={LABEL:SCOPE,'agentone.lease':row['id'],'agentone.execution':row['execution_id'],'agentone.purpose':'browser'}
        if any(container.labels.get(k)!=v for k,v in expected.items()) or row.get('backend_instance_id') and container.id!=row['backend_instance_id']:
            raise ValueError('Browser instance ownership mismatch')
        return container

    def command(self, row, operation):
        if operation not in ('ready','inspect','navigate_fixture','extract_fixture','shutdown'):
            raise ValueError('Browser candidate operation is not allowed')
        container=self.owned(row)
        if container is None:raise ValueError('Browser instance unavailable')
        result=container.exec_run(['python3','-I','-B','-c',COMMAND,operation])
        if result.exit_code or len(result.output)>16000:raise ValueError('Browser candidate command failed')
        return json.loads(result.output)

    def create(self, row):
        template=row.get('template',{})
        if any(template.get(k)!=v for k,v in PROFILE.items()) or row.get('purpose')!='browser' or row.get('runtime_kind')!='container':
            raise ValueError('Browser candidate template mismatch')
        with self.operation_lock(row):
            if self.owned(row) is not None:raise ValueError('Browser creation already has an instance; reconcile instead')
            self.client.images.get(IMAGE)
            container=self.client.containers.create(IMAGE,name=row['instance_name'],entrypoint=['python3','-I','-B','-u','-c',SERVICE],command=[],
                labels={LABEL:SCOPE,'agentone.managed':'true','agentone.lease':row['id'],'agentone.execution':row['execution_id'],'agentone.purpose':'browser'},
                user='1200:1201',environment={'HOME':'/tmp'},network_mode='none',read_only=True,cap_drop=['ALL'],
                security_opt=security_options(),nano_cpus=1000000000,mem_limit='768m',memswap_limit='768m',pids_limit=256,
                tmpfs={'/tmp':'rw,nosuid,nodev,size=128m,mode=1777'},shm_size='256m',log_config=self.docker.types.LogConfig(type='none'))
            container.start()
            deadline=time.monotonic()+30
            while time.monotonic()<deadline:
                if self.command(row,'ready').get('ready') is True:
                    if not sandbox_verified(self.command(row,'inspect')):
                        raise ValueError('Browser internal sandbox did not verify')
                    return {'backend_instance_id':container.id}
                container.reload()
                if container.status=='exited':break
                time.sleep(.2)
            raise TimeoutError('Browser candidate startup did not settle ready')

    def reconcile_and_destroy(self, row):
        try:
            with self.operation_lock(row):
                container=self.owned(row)
                observed=container is not None
                if observed:
                    container.reload()
                    if container.status=='running':
                        try:self.command(row,'shutdown')
                        except (self.docker.errors.APIError,ValueError):pass
                        deadline=time.monotonic()+5
                        while time.monotonic()<deadline:
                            container.reload()
                            if container.status!='running':break
                            time.sleep(.1)
                    try:container.remove(force=container.status=='running')
                    except self.docker.errors.APIError:
                        if self.owned(row) is not None:raise
                absent=self.owned(row) is None
                # An absent name alone cannot settle an unknown Docker create.
                return {'absent':absent,'creation_settled':absent and (observed or bool(row.get('backend_instance_id')))}
        except BlockingIOError:
            return {'absent':False,'creation_settled':False}
