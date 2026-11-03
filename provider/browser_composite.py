"""Candidate composite Browser lease; durable object facts, no public catalog."""
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import time

from .adapter import IMAGE as PROXY_IMAGE, LABEL, SCOPE
from .browser_adapter import BrowserAdapter, IMAGE, POLICY_ROOT, sandbox_verified, security_options
from .browser_network import BrowserNetwork, network_name
from .browser_runtime import COMMAND, SERVICE

PROFILE = {'runtime_kind':'container','purpose':'browser','image_digest':IMAGE.rsplit('@',1)[1],
           'profile_ref':'browser-chromium-https-example-v1','network_policy':'restricted','cpu':2,'memory_mb':832}
SYSCTLS = {'net.ipv4.ip_forward':'0','net.ipv4.conf.all.forwarding':'0','net.ipv4.conf.default.forwarding':'0',
           'net.ipv4.conf.lo.forwarding':'0','net.ipv6.conf.all.disable_ipv6':'1','net.ipv6.conf.default.disable_ipv6':'1'}
ENDPOINT = {'com.docker.network.endpoint.sysctls':'net.ipv4.conf.IFNAME.forwarding=0'}
ONLINE_SERVICE = SERVICE.replace('import http.server,json,subprocess', 'import http.server,json,os,subprocess').replace(
    "'--user-data-dir=/tmp/browser-profile'", "'--user-data-dir=/tmp/browser-profile','--proxy-server=http://'+os.environ['AGENTONE_BROWSER_PROXY'], '--proxy-bypass-list=<-loopback>','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE '+os.environ['AGENTONE_BROWSER_PROXY'].split(':')[0],'--disable-quic','--force-webrtc-ip-handling-policy=disable_non_proxied_udp','--disable-component-update','--disable-sync','--disable-default-apps'").replace("'pageLoad':5000", "'pageLoad':15000")
ONLINE_COMMAND = COMMAND.replace("'http://127.0.0.1:18080/catalog'", "'https://example.com/'").replace('timeout=8','timeout=20')
ONLINE_COMMAND = ONLINE_COMMAND.replace('url:location.href}', 'url:location.href,status:(performance.getEntriesByType("navigation")[0]||{}).responseStatus||0}')
ONLINE_COMMAND = ONLINE_COMMAND.replace('import json,sys,urllib.request','import json,re,sys,urllib.error,urllib.request').replace(
    ' with urllib.request.urlopen(request,timeout=20) as response:',
    " try:response=urllib.request.urlopen(request,timeout=20)\n except urllib.error.HTTPError as error:\n  codes=re.findall(r'net::ERR_[A-Z_]+',error.read(16000).decode(errors='replace'))\n  raise ValueError('WebDriver denied: '+(','.join(sorted(set(codes))) or 'HTTP_ERROR')) from None\n with response:")
# Reject malformed nested programs before any reservation reaches Docker.
compile(ONLINE_SERVICE,'<composite-browser-service>','exec')
compile(ONLINE_COMMAND,'<composite-browser-command>','exec')


def proxy_program(bind, peer, hosts=('example.com',)):
    from .browser_egress import allowed_hosts
    hosts=allowed_hosts(list(hosts))
    core = (Path(__file__).parent/'browser_egress.py').read_text()
    return """import json,signal,sys,threading
from pathlib import Path
signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
scope={'__name__':'agentone_egress_core'}
exec(%r,scope)
values=[p.read_text().strip() for p in Path('/proc/sys/net/ipv4/conf').glob('*/forwarding')]
if not values or any(v!='0' for v in values):raise ValueError('Proxy forwarding enabled')
def diagnostic(stage,error):
 Path('/tmp/connect-diagnostic.json').write_text(json.dumps({'stage':stage,'error_type':type(error).__name__}))
def resolve(host):
 try:return scope['resolve_public'](host)
 except Exception as error:diagnostic('dns',error);raise
def dial(host):
 try:return scope['connect_pinned'](host,resolver=resolve)
 except Exception as error:
  if not Path('/tmp/connect-diagnostic.json').exists():diagnostic('connect',error)
  raise
with scope['EgressServer']((%r,3128),%r,%r,dial=dial) as server:
 Path('/tmp/ready.json').write_text(json.dumps({'ready':True}))
 timer=threading.Timer(600,server.shutdown);timer.daemon=True;timer.start()
 try:server.serve_forever(poll_interval=.2)
 finally:timer.cancel()
""" % (core, bind, list(hosts), peer+'/32')


class CompositeBrowser(BrowserAdapter):
    navigation_target = 'validation-public-example'
    profile = PROFILE

    def configuration(self,row):
        return None

    def service_program(self):
        return ONLINE_SERVICE

    def command_program(self):
        return ONLINE_COMMAND

    def service_environment(self,proxy,*,row=None):
        return {'HOME':'/tmp','AGENTONE_BROWSER_PROXY':proxy}

    def proxy_service(self,bind,peer,*,row=None):
        return proxy_program(bind,peer)

    def __init__(self, root, client=None):
        super().__init__(root,client)
        self.networks = BrowserNetwork(self.client)
        self.journal_root = Path(root)/'browser-composites'
        self.journal_root.mkdir(mode=0o700,parents=True,exist_ok=True)

    @property
    def implementation_sha256(self):
        names = ['browser_composite.py','browser_adapter.py','browser_network.py','browser_runtime.py','browser_egress.py']
        raw = b''.join((Path(__file__).parent/name).read_bytes() for name in names)
        raw += PROXY_IMAGE.encode()+(POLICY_ROOT/'browser-seccomp.json').read_bytes()+(POLICY_ROOT/'browser.apparmor').read_bytes()
        return 'sha256:'+hashlib.sha256(raw).hexdigest()

    def path(self,row):
        return self.journal_root/(hashlib.sha256(row['id'].encode()).hexdigest()+'.json')

    def load(self,row):
        path = self.path(row)
        if not path.exists():return None
        value = json.loads(path.read_text())
        if value.get('identity') != [row['id'],row['execution_id'],row['instance_name']] or value.get('version')!=1:
            raise ValueError('Composite journal identity mismatch')
        if set(value)-{'identity','version','objects','pending','ready','closed','configuration'} or not {'identity','version','objects','pending','ready','closed'}<=set(value) or not isinstance(value['objects'],dict):
            raise ValueError('Composite journal malformed')
        return value

    def save(self,row,value):
        path=self.path(row);temp=path.with_suffix('.tmp')
        with temp.open('w') as stream:
            os.chmod(temp,0o600);json.dump(value,stream);stream.flush();os.fsync(stream.fileno())
        temp.replace(path)
        fd=os.open(self.journal_root,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)

    def mutation(self,row,journal,step,call,*,object_kind=None):
        journal['pending']=step;self.save(row,journal)
        try:result=call()
        except self.docker.errors.APIError as error:
            if getattr(getattr(error,'response',None),'status_code',None) is not None:
                journal['pending']=None;self.save(row,journal)
            raise
        if object_kind:journal['objects'][object_kind]=result.id
        journal['pending']=None;self.save(row,journal)
        return result

    def proxy(self,row,journal):
        try:item=self.client.containers.get(row['instance_name']+'-egress')
        except self.docker.errors.NotFound:return None
        expected={LABEL:SCOPE,'agentone.lease':row['id'],'agentone.execution':row['execution_id'],
                  'agentone.purpose':'browser','agentone.component':'egress'}
        if any(item.labels.get(k)!=v for k,v in expected.items()) or journal['objects'].get('egress',item.id)!=item.id:
            raise ValueError('Composite proxy ownership mismatch')
        return item

    def owned(self,row):
        item=super().owned(row)
        if item is not None:
            journal=self.load(row)
            if journal is None or journal['objects'].get('browser',item.id)!=item.id:
                raise ValueError('Composite browser identity mismatch')
        return item

    def command(self,row,operation):
        if operation not in ('ready','inspect','navigate_fixture','extract_fixture','shutdown'):
            raise ValueError('Composite Browser operation denied')
        return self._command(row,operation,self.command_program())

    def _command(self,row,operation,program,*arguments):
        item=self.owned(row)
        if item is None:raise ValueError('Composite Browser missing')
        result=item.exec_run(['python3','-I','-B','-c',program,operation,*arguments])
        if result.exit_code or len(result.output)>16000:
            import re
            codes=sorted(set(re.findall(rb'net::ERR_[A-Z_]+',result.output)))
            output=result.output.decode(errors='replace')
            categories=[name for name in ['SyntaxError','JSONDecodeError','FileNotFoundError','HTTP Error 500','HTTP Error 404','ConnectionRefusedError','TimeoutError','URLError','BrokenPipeError'] if name in output]
            diagnostic={'operation':operation,'exit_code':result.exit_code,'network_error_codes':[code.decode() for code in codes],'error_categories':categories}
            try:
                proxy=self.proxy(row,self.load(row))
                if proxy is not None:
                    status=proxy.exec_run(['python','-I','-c',"from pathlib import Path;p=Path('/tmp/connect-diagnostic.json');print(p.read_text() if p.exists() else '{}')"])
                    if not status.exit_code and len(status.output)<1024:
                        value=json.loads(status.output)
                        if set(value)=={'stage','error_type'}:diagnostic['egress']=value
            except Exception:pass
            (self.journal_root/(self.path(row).stem+'.'+operation+'.diagnostic.json')).write_text(json.dumps(diagnostic))
            raise ValueError('Composite Browser command failed')
        return json.loads(result.output)

    def create(self,row):
        if row.get('purpose')!='browser' or row.get('runtime_kind')!='container' or any(row.get('template',{}).get(k)!=v for k,v in self.profile.items()):
            raise ValueError('Composite template mismatch')
        with self.operation_lock(row):
            if self.load(row) is not None:raise ValueError('Composite already claimed; reconcile only')
            if super().owned(row) is not None or self.networks.owned(row) is not None:
                raise ValueError('Unjournaled composite object exists')
            if self.proxy(row,{'objects':{}}) is not None:
                raise ValueError('Unjournaled proxy exists')
            self.client.images.get(IMAGE);self.client.images.get(PROXY_IMAGE)
            journal={'version':1,'identity':[row['id'],row['execution_id'],row['instance_name']],
                     'objects':{},'pending':None,'ready':False,'closed':False}
            configuration=self.configuration(row)
            if configuration is not None:journal['configuration']=configuration
            self.save(row,journal)
            network=self.mutation(row,journal,'network_create',lambda:self.networks.create(row),object_kind='network')
            subnet=ipaddress.ip_network(network.attrs['IPAM']['Config'][0]['Subnet'])
            proxy_ip,browser_ip=str(subnet.network_address+2),str(subnet.network_address+3)
            def config(address):
                return {network.name:self.client.api.create_endpoint_config(ipv4_address=address,driver_opt=ENDPOINT)}
            common=dict(network=network.name,read_only=True,cap_drop=['ALL'],sysctls=dict(SYSCTLS),
                        log_config=self.docker.types.LogConfig(type='none'))
            proxy=self.mutation(row,journal,'egress_create',lambda:self.client.containers.create(PROXY_IMAGE,
                name=row['instance_name']+'-egress',entrypoint=['python','-I','-u','-c',self.proxy_service(proxy_ip,browser_ip,row=row)],command=[],
                networking_config=config(proxy_ip),user='65532:65532',security_opt=['no-new-privileges:true'],
                labels={LABEL:SCOPE,'agentone.lease':row['id'],'agentone.execution':row['execution_id'],'agentone.purpose':'browser','agentone.component':'egress'},
                mem_limit='64m',memswap_limit='64m',nano_cpus=1000000000,pids_limit=64,
                tmpfs={'/tmp':'rw,nosuid,nodev,noexec,size=16m,mode=1777'},**common),object_kind='egress')
            bridge=self.client.networks.get('bridge');bridge.reload()
            if bridge.attrs['Driver']!='bridge' or bridge.attrs['Internal']:raise ValueError('External bridge drift')
            self.mutation(row,journal,'egress_attach',lambda:bridge.connect(proxy,driver_opt=ENDPOINT))
            self.mutation(row,journal,'egress_start',proxy.start)
            deadline=time.monotonic()+20
            while time.monotonic()<deadline:
                proxy.reload()
                if proxy.status=='exited':raise ValueError('Proxy startup failed')
                result=proxy.exec_run(['python','-I','-c',"from pathlib import Path;p=Path('/tmp/ready.json');print(p.read_text() if p.exists() else '{}')"])
                if not result.exit_code and json.loads(result.output).get('ready'):break
                time.sleep(.2)
            else:raise TimeoutError('Proxy readiness timeout')
            container=self.mutation(row,journal,'browser_create',lambda:self.client.containers.create(IMAGE,
                name=row['instance_name'],entrypoint=['python3','-I','-B','-u','-c',self.service_program()],command=[],
                networking_config=config(browser_ip),user='1200:1201',environment=self.service_environment(proxy_ip+':3128',row=row),
                dns=['127.0.0.1'],dns_opt=['timeout:1','attempts:1'],security_opt=security_options(),
                labels={LABEL:SCOPE,'agentone.lease':row['id'],'agentone.execution':row['execution_id'],'agentone.purpose':'browser'},
                mem_limit='768m',memswap_limit='768m',nano_cpus=1000000000,pids_limit=256,
                tmpfs={'/tmp':'rw,nosuid,nodev,size=128m,mode=1777'},shm_size='256m',**common),object_kind='browser')
            self.mutation(row,journal,'browser_start',container.start)
            container.reload();proxy.reload()
            if set(container.attrs['NetworkSettings']['Networks'])!={network.name} or container.attrs['NetworkSettings']['Networks'][network.name]['IPAddress']!=browser_ip or proxy.attrs['NetworkSettings']['Networks'][network.name]['IPAddress']!=proxy_ip:
                raise ValueError('Composite actual network mismatch')
            deadline=time.monotonic()+40
            while time.monotonic()<deadline:
                if self.command(row,'ready').get('ready'):
                    if not sandbox_verified(self.command(row,'inspect')):raise ValueError('Browser sandbox not verified')
                    journal['ready']=True;self.save(row,journal)
                    return {'backend_instance_id':container.id}
                container.reload()
                if container.status=='exited':break
                time.sleep(.2)
            raise TimeoutError('Composite Browser startup timeout')

    def reconcile_and_destroy(self,row):
        try:
            with self.operation_lock(row):
                journal=self.load(row)
                if journal is None or journal['pending'] is not None:
                    return {'absent':False,'creation_settled':False}
                network_row=row|{'network_id':journal['objects'].get('network')}
                # Validate every currently visible identity before deleting any.
                browser=self.owned(row);proxy=self.proxy(row,journal);self.networks.owned(network_row)
                if browser is not None:
                    browser.reload()
                    if browser.status=='running':
                        try:self.command(row,'shutdown')
                        except (self.docker.errors.APIError,ValueError):pass
                        deadline=time.monotonic()+5
                        while time.monotonic()<deadline:
                            browser.reload()
                            if browser.status!='running':break
                            time.sleep(.1)
                    try:browser.remove(force=browser.status=='running')
                    except self.docker.errors.APIError:
                        if self.owned(row) is not None:raise
                if proxy is not None:
                    proxy.reload()
                    if proxy.status=='running':proxy.stop(timeout=3)
                    try:proxy.remove()
                    except self.docker.errors.APIError:
                        if self.proxy(row,journal) is not None:raise
                network_absent=self.networks.destroy(network_row)['absent']
                absent=self.owned(row) is None and self.proxy(row,journal) is None and network_absent
                if absent:journal['closed']=True;self.save(row,journal)
                return {'absent':absent,'creation_settled':absent}
        except BlockingIOError:
            return {'absent':False,'creation_settled':False}
