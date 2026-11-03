import contextlib
import socket
import socketserver
import threading
import unittest
from unittest.mock import Mock,patch

from provider.browser_egress import EgressServer,MAX_BYTES,connect_header,connect_pinned,hostname,allowed_hosts,public_ip,resolve_public,target_url,DNS_SLOTS

CONNECT=b'CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n'


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        data=self.request.recv(1024)
        if data:self.request.sendall(data)


@contextlib.contextmanager
def running(server):
    thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.02},daemon=True);thread.start()
    try:yield server
    finally:server.shutdown();server.server_close();thread.join(2)


def headers(sock):
    result=b''
    while not result.endswith(b'\r\n\r\n'):
        chunk=sock.recv(1)
        if not chunk:break
        result+=chunk
    return result


class EgressPolicyTests(unittest.TestCase):
    def test_exact_hostnames_and_bounded_host_allowlist(self):
        self.assertEqual(allowed_hosts(['example.com']),('example.com',))
        for value in ['localhost','127.0.0.1','127.1','2130706433','example.com.','*.example.com','Example.com','éxample.com','-x.example.com','example.com@evil.com']:
            with self.subTest(value=value),self.assertRaises(ValueError):hostname(value)
        for value in [[],['example.com']*2,[['example.com']],['a.com']*9]:
            with self.assertRaises(ValueError):allowed_hosts(value)

    def test_https_only_with_no_credentials_or_port_escape(self):
        self.assertEqual(target_url('https://example.com/a?b=1',('example.com',)),'https://example.com/a?b=1')
        for value in ['http://example.com/','https://example.com:444/','https://example.com@evil.com/','https://u:p@example.com/','https://example.com.evil.com/','https://example.com./','https://example.com/#x','https://example.com/\nX','https://example.com\\@evil.com','https://127.0.0.1/','https://[::1]/']:
            with self.subTest(value=value),self.assertRaises(ValueError):target_url(value,('example.com',))

    def test_special_private_and_transition_addresses_rejected(self):
        for value in ['127.0.0.1','10.0.0.1','172.16.0.1','192.168.1.1','169.254.169.254','100.64.0.1','0.0.0.0','224.0.0.1','255.255.255.255','::1','fe80::1','fc00::1','ff0e::1','::ffff:8.8.8.8','64:ff9b::a00:1','2002:0808:0808::1','2606:4700:4700::1111%lo']:
            with self.subTest(value=value),self.assertRaises(ValueError):public_ip(value)
        self.assertEqual(public_ip('1.1.1.1'),'1.1.1.1')
        self.assertEqual(public_ip('2606:4700:4700::1111'),'2606:4700:4700::1111')

    def test_mixed_dns_answer_rejected_before_any_connection(self):
        connector=Mock()
        with self.assertRaises(ValueError):connect_pinned('example.com',resolver=lambda host:['1.1.1.1','127.0.0.1'],connector=connector)
        connector.assert_not_called()
        answers=[(socket.AF_INET,socket.SOCK_STREAM,6,'',('1.1.1.1',443)),(socket.AF_INET,socket.SOCK_STREAM,6,'',('10.0.0.1',443))]
        with patch('provider.browser_egress.socket.getaddrinfo',return_value=answers) as dns:
            with self.assertRaises(ValueError):resolve_public('example.com')
        self.assertEqual(dns.call_args.kwargs['family'],socket.AF_INET)

    def test_numeric_ip_connection_is_pinned_and_peer_verified(self):
        conn=Mock();conn.getpeername.return_value=('1.1.1.1',443)
        resolver=Mock(return_value=['1.1.1.1']);connector=Mock(return_value=conn)
        self.assertIs(connect_pinned('example.com',resolver,connector),conn)
        self.assertEqual(connector.call_args.args,(('1.1.1.1',443),))
        resolver.assert_called_once_with('example.com')
        conn.getpeername.return_value=('127.0.0.1',443)
        with self.assertRaises(ValueError):connect_pinned('example.com',resolver,connector)
        conn.close.assert_called_once()

    def test_dns_pool_does_not_queue_unbounded_tasks(self):
        acquired=[]
        try:
            for _ in range(4):acquired.append(DNS_SLOTS.acquire(blocking=False))
            self.assertTrue(all(acquired))
            with self.assertRaises(TimeoutError):resolve_public('example.com')
        finally:
            for value in acquired:
                if value:DNS_SLOTS.release()

    def test_strict_connect_protocol_and_header_limits(self):
        self.assertEqual(connect_header(CONNECT,('example.com',)),'example.com')
        for raw in [b'GET http://example.com/ HTTP/1.1\r\n\r\n',b'CONNECT example.com:80 HTTP/1.1\r\n\r\n',b'CONNECT example.org:443 HTTP/1.1\r\n\r\n',CONNECT.replace(b'Host: example.com',b'Host: example.org'),CONNECT.replace(b'Host:',b'Content-Length: 1\r\nHost:'),CONNECT.replace(b'Host:',b'Proxy-Authorization: secret\r\nHost:'),CONNECT.replace(b'Host:',b'Host: example.com:443\r\nHost:'),b'X'*8193]:
            with self.subTest(raw=raw[:40]),self.assertRaises(ValueError):connect_header(raw,('example.com',))

    def test_configured_budgets_cannot_be_unbounded(self):
        for extra in [{'max_bytes':MAX_BYTES+1},{'max_active':True},{'max_connections':0}]:
            with self.assertRaises(ValueError):EgressServer(('127.0.0.1',0),['example.com'],'127.0.0.0/8',**extra)


class EgressTransportTests(unittest.TestCase):
    def server(self,**options):
        return EgressServer(('127.0.0.1',0),['example.com'],'127.0.0.0/8',**options)

    def test_connect_tunnel_forwards_opaque_bytes(self):
        with running(socketserver.ThreadingTCPServer(('127.0.0.1',0),Echo)) as echo:
            dial=Mock(side_effect=lambda host:socket.create_connection(echo.server_address,timeout=2))
            with running(self.server(dial=dial)) as proxy:
                with socket.create_connection(proxy.server_address,timeout=2) as client:
                    client.sendall(CONNECT);self.assertIn(b'200',headers(client))
                    client.sendall(b'opaque-data');self.assertEqual(client.recv(1024),b'opaque-data')
                dial.assert_called_once_with('example.com')
                self.assertGreaterEqual(proxy.byte_count,len(CONNECT)+len(b'opaque-data')*2)

    def test_denied_destination_never_dials(self):
        dial=Mock()
        with running(self.server(dial=dial)) as proxy:
            with socket.create_connection(proxy.server_address,timeout=2) as client:
                client.sendall(CONNECT.replace(b'example.com',b'evil.test'));self.assertIn(b'403',headers(client))
        dial.assert_not_called()

    def test_client_subnet_filter_is_enforced(self):
        dial=Mock()
        with running(EgressServer(('127.0.0.1',0),['example.com'],'192.168.0.0/24',dial=dial)) as proxy:
            with socket.create_connection(proxy.server_address,timeout=2) as client:self.assertEqual(client.recv(1),b'')
        dial.assert_not_called()

    def test_byte_budget_stops_tunnel_before_forwarding_over_limit(self):
        with running(socketserver.ThreadingTCPServer(('127.0.0.1',0),Echo)) as echo:
            with running(self.server(dial=lambda host:socket.create_connection(echo.server_address),max_bytes=len(CONNECT)+4)) as proxy:
                with socket.create_connection(proxy.server_address,timeout=2) as client:
                    client.sendall(CONNECT);self.assertIn(b'200',headers(client))
                    client.sendall(b'too-long');self.assertEqual(client.recv(1),b'')
                self.assertLessEqual(proxy.byte_count,len(CONNECT)+4)

    def test_total_connections_limit_survives_individual_socket_close(self):
        left,right=socket.socketpair()
        try:
            with running(self.server(dial=lambda host:left,max_connections=1)) as proxy:
                with socket.create_connection(proxy.server_address,timeout=2) as client:
                    client.sendall(CONNECT);self.assertIn(b'200',headers(client))
                with socket.create_connection(proxy.server_address,timeout=2) as second:self.assertEqual(second.recv(1),b'')
        finally:left.close();right.close()

    def test_active_limit_rejects_extra_connection_without_dialing(self):
        left,right=socket.socketpair();dial=Mock(return_value=left)
        try:
            with running(self.server(dial=dial,max_active=1)) as proxy:
                with socket.create_connection(proxy.server_address,timeout=2) as first:
                    first.sendall(CONNECT);self.assertIn(b'200',headers(first))
                    with socket.create_connection(proxy.server_address,timeout=2) as second:self.assertEqual(second.recv(1),b'')
                dial.assert_called_once()
        finally:left.close();right.close()
