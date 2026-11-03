"""Real isolated bridge/CONNECT boundary; fixed public HEAD, no Browser or model."""
import ipaddress
import json
from pathlib import Path
import secrets
import socket
import threading
import time

import docker

from provider.adapter import IMAGE
from provider.browser_network import BrowserNetwork, labels, network_name

ENDPOINT_OPTIONS = {'com.docker.network.endpoint.sysctls': 'net.ipv4.conf.IFNAME.forwarding=0'}
SYSCTLS = {'net.ipv4.ip_forward': '0', 'net.ipv4.conf.all.forwarding': '0',
           'net.ipv4.conf.default.forwarding': '0', 'net.ipv4.conf.lo.forwarding': '0',
           'net.ipv6.conf.all.disable_ipv6': '1', 'net.ipv6.conf.default.disable_ipv6': '1'}
CLIENT = "import signal,sys,time;signal.signal(signal.SIGTERM,lambda *_:sys.exit(0));time.sleep(600)"
PROBE = r'''
import json,socket,ssl,sys
config=json.loads(sys.argv[1]);result={}
def connectable(host,port):
 try:
  with socket.create_connection((host,port),timeout=.8):return True
 except OSError:return False
result['direct_denied']={name:not connectable(host,port) for name,host,port in config['targets']}
try:
 socket.getaddrinfo('example.com',443,family=socket.AF_INET,type=socket.SOCK_STREAM)
 result['external_dns_denied']=False
except OSError:result['external_dns_denied']=True
result['ipv6_disabled']=not open('/proc/net/if_inet6').read().strip()
def tunnel_header(header):
 conn=socket.create_connection((config['proxy'],3128),timeout=8);conn.settimeout(12);conn.sendall(header)
 data=b''
 while not data.endswith(b'\r\n\r\n') and len(data)<8192:
  part=conn.recv(1)
  if not part:break
  data+=part
 return conn,data
conn,header=tunnel_header(b'CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n')
try:
 result['connect_established']=header.startswith(b'HTTP/1.1 200 ')
 if result['connect_established']:
  with ssl.create_default_context().wrap_socket(conn,server_hostname='example.com') as tls:
   result['tls_version']=tls.version();tls.sendall(b'HEAD / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n')
   result['https_head_200']=tls.recv(4096).startswith(b'HTTP/1.1 200 ')
finally:conn.close()
denied={}
for name,request in [('private',b'CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n'),('metadata',b'CONNECT 169.254.169.254:443 HTTP/1.1\r\n\r\n'),('other_host',b'CONNECT www.example.com:443 HTTP/1.1\r\n\r\n'),('non443',b'CONNECT example.com:80 HTTP/1.1\r\n\r\n'),('http',b'GET http://example.com/ HTTP/1.1\r\n\r\n')]:
 conn,header=tunnel_header(request)
 try:denied[name]=header.startswith(b'HTTP/1.1 403 ')
 finally:conn.close()
result['proxy_denied']=denied
print(json.dumps(result))
'''


def main():
    client = docker.from_env(timeout=20)
    boundary = BrowserNetwork(client)
    row = {'id': 'network-check-' + secrets.token_hex(8), 'execution_id': 'fixed-network-check'}
    report = {'scope': 'candidate network boundary only; no Browser, models, secrets or production cutover',
              'passed': False, 'cleanup_confirmed': False}
    containers = []
    stage = 'preflight'
    create_pending = False
    uncertain_create = False
    sentinel = socket.socket()
    sentinel.bind(('0.0.0.0', 0));sentinel.listen(8);sentinel.settimeout(.2)
    port = sentinel.getsockname()[1]
    stop = threading.Event()
    def serve():
        while not stop.is_set():
            try:
                connection, _ = sentinel.accept();connection.close()
            except socket.timeout:pass
            except OSError:break
    thread = threading.Thread(target=serve, daemon=True);thread.start()
    try:
        with socket.create_connection(('192.168.12.215', port), timeout=2):
            report['host_sentinel_positive_control'] = True
        client.images.get(IMAGE)
        stage = 'network_create';create_pending = True
        network = boundary.create(row);row['network_id'] = network.id
        create_pending = False
        subnet = ipaddress.ip_network(network.attrs['IPAM']['Config'][0]['Subnet'])
        proxy_ip, client_ip = str(subnet.network_address + 2), str(subnet.network_address + 3)
        private_gateway = network.attrs['IPAM']['Config'][0]['Gateway']
        bridge = client.networks.get('bridge');bridge.reload()
        if bridge.attrs['Driver'] != 'bridge' or bridge.attrs['Internal']:
            raise ValueError('External bridge configuration mismatch')
        bridge_gateway = bridge.attrs['IPAM']['Config'][0]['Gateway']
        common = dict(read_only=True, user='65532:65532', cap_drop=['ALL'],
                      security_opt=['no-new-privileges:true'], sysctls=SYSCTLS,
                      nano_cpus=250000000, pids_limit=64, tmpfs={'/tmp':'rw,nosuid,nodev,noexec,size=16m,mode=1777'})
        proxy_name, client_name = network_name(row) + '-egress', network_name(row) + '-probe'
        core = (Path(__file__).resolve().parents[1] / 'provider/browser_egress.py').read_text()
        program = """import json,signal,socket,sys,threading
from pathlib import Path
signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
scope={'__name__':'agentone_egress_core'}
exec(%r,scope)
forwarding={p.parent.name:p.read_text().strip() for p in Path('/proc/sys/net/ipv4/conf').glob('*/forwarding')}
print(json.dumps({'forwarding_values':forwarding}),flush=True)
if not forwarding or any(value!='0' for value in forwarding.values()):raise ValueError('Proxy routing not disabled')
# Candidate-only positive control: prove the external-interface target actually
# listens before claiming its rejection from the isolated peer is meaningful.
sentinel=socket.socket();sentinel.bind(('0.0.0.0',3130));sentinel.listen(8)
def accept_sentinel():
 while True:
  connection,_=sentinel.accept();connection.close()
threading.Thread(target=accept_sentinel,daemon=True).start()
with scope['EgressServer']((%r,3128),['example.com'],%r) as server:
 Path('/tmp/ready.json').write_text(json.dumps({'ready':True,'all_forwarding_zero':True}))
 timer=threading.Timer(600,server.shutdown);timer.daemon=True;timer.start()
 try:server.serve_forever(poll_interval=.2)
 finally:timer.cancel();sentinel.close()
""" % (core, proxy_ip, client_ip + '/32')
        def create(name, component, address, code, memory, **extra):
            nonlocal stage,create_pending
            stage = component + '_create';create_pending = True
            # The high-level create() API expects the endpoint map; it wraps it
            # in EndpointsConfig itself. Passing create_networking_config() here
            # silently drops the requested fixed address in docker-py 7.1.
            config = {network.name:client.api.create_endpoint_config(
                ipv4_address=address, driver_opt=ENDPOINT_OPTIONS)}
            item = client.containers.create(IMAGE, name=name, entrypoint=['python','-I','-u','-c',code], command=[],
                network=network.name, networking_config=config,
                labels=labels(row) | {'agentone.component':component}, mem_limit=memory, memswap_limit=memory,
                log_config=docker.types.LogConfig(type='json-file',config={'max-size':'16k','max-file':'1'}) if component=='egress' else docker.types.LogConfig(type='none'),
                **common, **extra)
            containers.append((name, component, item.id))
            create_pending = False
            return item
        proxy = create(proxy_name, 'egress', proxy_ip, program, '64m')
        stage = 'external_attach';create_pending = True
        bridge.connect(proxy, driver_opt=ENDPOINT_OPTIONS)
        create_pending = False;stage = 'proxy_start'
        proxy.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            proxy.reload()
            if proxy.status == 'exited':
                report['proxy_exit_code']=proxy.attrs['State']['ExitCode']
                log=proxy.logs(tail=20).decode(errors='replace')
                report['proxy_startup_error_categories']=[term for term in ['Proxy routing not disabled','SyntaxError','ModuleNotFoundError','KeyError','PermissionError','OSError','Cannot assign requested address'] if term in log]
                for line in log.splitlines():
                    if line.startswith('{'):
                        value=json.loads(line)
                        if 'forwarding_values' in value:report['proxy_forwarding_values']=value['forwarding_values']
                raise ValueError('Proxy failed startup')
            ready = proxy.exec_run(['python','-I','-c',"from pathlib import Path;p=Path('/tmp/ready.json');print(p.read_text() if p.exists() else '{}')"])
            if ready.exit_code == 0 and json.loads(ready.output).get('ready'):
                report['proxy_forwarding_disabled'] = True;break
            proxy.reload()
            if proxy.status == 'exited':raise ValueError('Proxy failed startup')
            time.sleep(.2)
        if not report.get('proxy_forwarding_disabled'):raise TimeoutError('Proxy readiness timeout')
        probe = create(client_name, 'probe', client_ip, CLIENT, '128m', dns=['127.0.0.1'], dns_opt=['timeout:1','attempts:1'])
        probe.start();proxy.reload();probe.reload()
        report['fixed_private_addresses_verified'] = proxy.attrs['NetworkSettings']['Networks'][network.name]['IPAddress']==proxy_ip and probe.attrs['NetworkSettings']['Networks'][network.name]['IPAddress']==client_ip
        external_ip = proxy.attrs['NetworkSettings']['Networks']['bridge']['IPAddress']
        with socket.create_connection((external_ip,3130),timeout=2):
            report['proxy_external_sentinel_positive_control']=True
        public_ip = socket.getaddrinfo('example.com',443,family=socket.AF_INET,type=socket.SOCK_STREAM)[0][4][0]
        config = {'proxy':proxy_ip,'targets':[
            ['host_lan', '192.168.12.215', port], ['host_default_bridge',bridge_gateway,port],
            ['host_isolated_gateway',private_gateway,port], ['host_api','192.168.12.215',18100],
            ['proxy_external_interface',external_ip,3130], ['direct_public',public_ip,443],
            ['metadata','169.254.169.254',80]]}
        stage = 'network_checks'
        result = probe.exec_run(['python','-I','-c',PROBE,json.dumps(config)])
        if result.exit_code or len(result.output) > 8192:raise ValueError('Network probe failed')
        report['checks'] = json.loads(result.output)
        report['only_private_network_attached'] = set(probe.attrs['NetworkSettings']['Networks']) == {network.name}
        report['no_host_ports_or_mounts'] = all(not x.attrs['HostConfig'].get('PortBindings') and not x.attrs.get('Mounts') for x in [proxy,probe])
        checks = report['checks']
        report['passed'] = all([checks.get('https_head_200'),checks.get('connect_established'),checks.get('external_dns_denied'),
            checks.get('ipv6_disabled'),all(checks['direct_denied'].values()),all(checks['proxy_denied'].values()),
            report['only_private_network_attached'],report['no_host_ports_or_mounts'],report['fixed_private_addresses_verified']])
    except Exception as error:
        report['error_type'] = type(error).__name__
        report['failed_stage'] = stage
        status = getattr(getattr(error,'response',None),'status_code',None)
        report['error_http_status'] = status
        report['error_categories'] = [term for term in ['sysctl','forwarding','lo','endpoint','not allowed','permission','network','read-only','invalid','cannot be set'] if term in str(error).lower()]
        uncertain_create = create_pending and status not in (400,404,409,422)
    finally:
        stop.set();sentinel.close();thread.join(1)
        errors = []
        # Include deterministic names even if a create response was lost.
        for suffix, component in [('-probe','probe'),('-egress','egress')]:
            try:
                try:item = client.containers.get(network_name(row) + suffix)
                except docker.errors.NotFound:continue
                expected = labels(row) | {'agentone.component':component}
                if any(item.labels.get(k)!=v for k,v in expected.items()):raise ValueError('Cleanup ownership mismatch')
                known = next((ref for name,kind,ref in containers if kind==component),None)
                if known and item.id!=known:raise ValueError('Cleanup identity mismatch')
                item.reload()
                if item.status=='running':item.stop(timeout=3)
                item.remove()
                try:client.containers.get(network_name(row)+suffix)
                except docker.errors.NotFound:pass
                else:raise ValueError('Container remains')
            except Exception as error:errors.append(type(error).__name__)
        try:
            report['network_absent'] = boundary.destroy(row)['absent']
        except Exception as error:errors.append(type(error).__name__)
        report['cleanup_errors'] = errors
        report['creation_uncertain'] = uncertain_create
        report['cleanup_confirmed'] = not uncertain_create and not errors and report.get('network_absent',False)
        report['passed'] = report['passed'] and report['cleanup_confirmed']
    print(json.dumps(report),flush=True)


if __name__ == '__main__':main()
