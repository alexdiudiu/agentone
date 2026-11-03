"""Bounded CONNECT policy core. Not wired into Browser networks yet."""
import concurrent.futures
import ipaddress
import re
import select
import socket
import socketserver
import threading
import time
from urllib.parse import urlsplit

MAX_HEADER=8192
MAX_BYTES=8*1024*1024
MAX_CONNECTIONS=128
MAX_ACTIVE=16
DNS_POOL=concurrent.futures.ThreadPoolExecutor(max_workers=4,thread_name_prefix='egress-dns')
DNS_SLOTS=threading.BoundedSemaphore(4)


def hostname(value):
    if type(value) is not str or len(value)>253 or value!=value.lower() or not value.isascii():
        raise ValueError('Invalid egress hostname')
    labels=value.split('.')
    if len(labels)<2 or labels[-1].isdigit() or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?',part) for part in labels):
        raise ValueError('Invalid egress hostname')
    try:ipaddress.ip_address(value)
    except ValueError:pass
    else:raise ValueError('IP literal targets are not allowed')
    return value


def allowed_hosts(values):
    if type(values) not in (list,tuple) or not 1<=len(values)<=8 or any(type(v) is not str for v in values) or len(set(values))!=len(values):
        raise ValueError('Invalid egress allowlist')
    return tuple(hostname(value) for value in values)


def target_url(value, hosts):
    if type(value) is not str or len(value)>2048 or not value.isascii() or any(ord(c)<=32 or ord(c)==127 for c in value) or '\\' in value:
        raise ValueError('Invalid egress URL')
    parsed=urlsplit(value)
    if parsed.scheme!='https' or parsed.username is not None or parsed.password is not None or parsed.fragment or not parsed.hostname:
        raise ValueError('Only authorized HTTPS URLs are allowed')
    host=hostname(parsed.hostname)
    if parsed.netloc not in (host,host+':443') or parsed.port not in (None,443) or host not in hosts:
        raise ValueError('Egress target is not allowed')
    return value


def public_ip(value):
    if type(value) is not str or '%' in value:raise ValueError('Invalid public IP')
    address=ipaddress.ip_address(value)
    if not address.is_global or address.is_multicast or address.is_reserved or address.is_loopback or address.is_link_local or address.is_unspecified:
        raise ValueError('Egress address is not public unicast')
    if address.version==6 and (address not in ipaddress.ip_network('2000::/3') or address.ipv4_mapped is not None or address.sixtofour is not None or address.teredo is not None):
        raise ValueError('IPv6 transition addresses are not allowed')
    return str(address)


def resolve_public(host):
    if not DNS_SLOTS.acquire(blocking=False):raise TimeoutError('DNS capacity exhausted')
    def resolve():
        # First version routes IPv4 only. Do not wait on an unavailable IPv6 DNS
        # path, and never fall back to an unchecked address family.
        try:return socket.getaddrinfo(host,443,family=socket.AF_INET,type=socket.SOCK_STREAM)
        finally:DNS_SLOTS.release()
    try:future=DNS_POOL.submit(resolve)
    except BaseException:
        DNS_SLOTS.release();raise
    answers=future.result(timeout=5)
    if not answers or len(answers)>64:raise ValueError('Invalid DNS response')
    # Reject the entire answer set if even one address is private/special.
    return sorted({public_ip(row[4][0]) for row in answers},key=lambda value:ipaddress.ip_address(value).version)


def connect_pinned(host,resolver=resolve_public,connector=socket.create_connection):
    addresses=resolver(host)
    if not addresses or len(addresses)>64:raise ValueError('Invalid DNS response')
    addresses=[public_ip(address) for address in addresses]
    deadline=time.monotonic()+5
    for address in addresses:
        remaining=deadline-time.monotonic()
        if remaining<=0:break
        try:
            conn=connector((address,443),timeout=min(2,remaining))
        except OSError:continue
        try:
            if public_ip(conn.getpeername()[0])!=address:raise ValueError('Egress peer changed')
            return conn
        except BaseException:
            conn.close();raise
    raise TimeoutError('Egress connection unavailable')


def connect_header(raw,hosts):
    if type(raw) is not bytes or len(raw)>MAX_HEADER or not raw.endswith(b'\r\n\r\n'):
        raise ValueError('Invalid CONNECT framing')
    lines=raw.decode('ascii').split('\r\n')
    match=re.fullmatch(r'CONNECT ([a-z0-9.-]+):443 HTTP/1\.[01]',lines[0])
    if not match or hostname(match[1]) not in hosts:raise ValueError('CONNECT destination denied')
    authority=match[1]+':443';seen=set()
    for line in lines[1:-2]:
        name,separator,value=line.partition(':')
        if not separator or not re.fullmatch(r'[A-Za-z0-9-]+',name) or any(ord(c)<32 and c!='\t' for c in value):
            raise ValueError('Invalid CONNECT header')
        name=name.lower()
        if name in seen or name in ('content-length','transfer-encoding','proxy-authorization'):
            raise ValueError('Unsupported CONNECT header')
        seen.add(name)
        if name=='host' and value.strip()!=authority:raise ValueError('CONNECT Host mismatch')
    return match[1]


class EgressServer(socketserver.ThreadingMixIn,socketserver.TCPServer):
    allow_reuse_address=True
    daemon_threads=True
    request_queue_size=32

    def __init__(self,address,hosts,client_network,*,dial=connect_pinned,max_bytes=MAX_BYTES,max_connections=MAX_CONNECTIONS,max_active=MAX_ACTIVE):
        self.hosts=allowed_hosts(hosts)
        for value,maximum in ((max_bytes,MAX_BYTES),(max_connections,MAX_CONNECTIONS),(max_active,MAX_ACTIVE)):
            if type(value) is not int or not 1<=value<=maximum:raise ValueError('Invalid egress budget')
        self.client_network=ipaddress.ip_network(client_network)
        self.dial=dial
        self.max_bytes=max_bytes;self.max_connections=max_connections
        self.slots=threading.BoundedSemaphore(max_active)
        self.mutex=threading.Lock();self.byte_count=0;self.connections=0
        super().__init__(address,EgressHandler)

    def handle_error(self,request,address):
        # Never echo connection details or raw requests into operational logs.
        pass

    def process_request(self,request,address):
        if ipaddress.ip_address(address[0]) not in self.client_network or not self.slots.acquire(blocking=False):
            self.shutdown_request(request);return
        with self.mutex:
            self.connections+=1
            permitted=self.connections<=self.max_connections and self.byte_count<self.max_bytes
        if not permitted:
            self.slots.release();self.shutdown_request(request);return
        try:super().process_request(request,address)
        except BaseException:
            self.slots.release();raise

    def process_request_thread(self,request,address):
        try:super().process_request_thread(request,address)
        finally:self.slots.release()

    def charge(self,amount):
        with self.mutex:
            if self.byte_count+amount>self.max_bytes:raise ValueError('Egress byte budget exhausted')
            self.byte_count+=amount


class EgressHandler(socketserver.BaseRequestHandler):
    def handle(self):
        upstream=None;established=False
        try:
            self.request.settimeout(5)
            header=b''
            header_deadline=time.monotonic()+5
            while not header.endswith(b'\r\n\r\n'):
                remaining=header_deadline-time.monotonic()
                if remaining<=0:raise TimeoutError('CONNECT header deadline exceeded')
                self.request.settimeout(remaining)
                chunk=self.request.recv(1)
                if not chunk:raise ValueError('Incomplete CONNECT')
                header+=chunk
                if len(header)>MAX_HEADER:raise ValueError('CONNECT limit exceeded')
            host=connect_header(header,self.server.hosts)
            self.server.charge(len(header))
            upstream=self.server.dial(host)
            self.request.sendall(b'HTTP/1.1 200 Connection Established\r\n\r\n')
            established=True
            self.request.settimeout(5)
            upstream.settimeout(5)
            deadline=time.monotonic()+45
            while time.monotonic()<deadline:
                ready,_,_=select.select([self.request,upstream],[],[],min(5,max(0,deadline-time.monotonic())))
                if not ready:break
                for source in ready:
                    data=source.recv(16384)
                    if not data:return
                    self.server.charge(len(data))
                    (upstream if source is self.request else self.request).sendall(data)
        except (ValueError,UnicodeError,OSError,TimeoutError):
            if not established:
                try:self.request.sendall(b'HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n')
                except OSError:pass
        finally:
            if upstream is not None:upstream.close()


def main():
    import json,os
    hosts=json.loads(os.environ['AGENTONE_EGRESS_HOSTS'])
    with EgressServer(('0.0.0.0',3128),hosts,os.environ['AGENTONE_EGRESS_CLIENT_NETWORK']) as server:
        timer=threading.Timer(600,server.shutdown);timer.daemon=True;timer.start()
        try:server.serve_forever(poll_interval=.2)
        finally:timer.cancel()


if __name__=='__main__':main()
