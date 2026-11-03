import json
import unittest
from unittest.mock import Mock,patch
from provider.mcp_remote_backend import RemoteConnection,RemoteMCPBackend
from provider.mcp_remote_contract import request,endpoint,without_titles

TOKEN='test-fixed-token-abcdefghijkl'
class RemoteMCPTests(unittest.TestCase):
    def test_host_connection_redacts_and_only_https_is_default(self):
        for url in ['http://example.com/mcp','file:///etc/passwd','https://user:secret@example.com/mcp','https://example.com/mcp?token=x','https://example.com/mcp#x','https://example.com/\n']:
            with self.assertRaises(ValueError):RemoteConnection(url,TOKEN)
        c=RemoteConnection('https://example.com/mcp',TOKEN)
        self.assertNotIn(TOKEN,repr(c));self.assertNotIn('example.com',json.dumps(c.public()))
        self.assertEqual(c.public(),RemoteConnection(c.url,'a-new-token-abcdefghijkl').public())
        self.assertNotEqual(c.public(),RemoteConnection(c.url,TOKEN,ca_pem='CA').public())
        with self.assertRaises(ValueError):RemoteConnection('http://192.168.1.1/mcp',TOKEN,allow_loopback_http=True)
        endpoint('http://127.0.0.1:1234/mcp',True)

    def test_guest_cannot_override_connections_credentials_commands_or_unknown_tools(self):
        base={'seq':1,'op':'mcp.call','tool':'runtime_info','arguments':{'kind':'vm'}}
        for key in ['url','headers','token','owner','command','connection_id']:
            with self.assertRaises(ValueError):request(base|{key:'forged'})
        for tool,args in [('foreign',{}),('runtime_info',{'kind':'vm','url':'foreign'}),('workspace_rules',{'x':1})]:
            with self.assertRaises(ValueError):request(base|{'tool':tool,'arguments':args})
        self.assertEqual(request(base),base)
        with self.assertRaises(ValueError):request({'seq':True,'op':'mcp.list'})

    def test_helper_only_gets_credentials_on_stdin_and_is_reaped(self):
        child=Mock(pid=12345,returncode=0);child.poll.return_value=0
        backend=RemoteMCPBackend(RemoteConnection('https://example.com/mcp',TOKEN))
        def spawn(*args,**kw):
            self.assertNotIn(TOKEN,str(args)+str(kw['env']))
            kw['stdout'].write(b'{"result":{"total":42}}');return child
        with patch('provider.mcp_remote_backend.subprocess.Popen',side_effect=spawn),patch('provider.mcp_remote_backend.os.killpg') as kill:
            self.assertEqual(backend({'seq':1,'op':'mcp.list'})['result']['total'],42)
        self.assertIn(TOKEN.encode(),child.stdin.write.call_args.args[0]);child.wait.assert_called_once();kill.assert_called_once()

    def test_timeout_and_cancellation_always_reap_helper_and_do_not_retry(self):
        for cancel in [False,True]:
            child=Mock(pid=12345);child.poll.return_value=None
            backend=RemoteMCPBackend(RemoteConnection('https://example.com/mcp',TOKEN))
            check=Mock(side_effect=[None,InterruptedError('cancel')]) if cancel else Mock()
            with patch('provider.mcp_remote_backend.subprocess.Popen',return_value=child) as spawn,patch('provider.mcp_remote_backend.os.killpg') as kill,patch('provider.mcp_remote_backend.time.monotonic',side_effect=[0,6]):
                with self.assertRaises(InterruptedError if cancel else TimeoutError):backend({'seq':1,'op':'mcp.list'},check)
                self.assertEqual(spawn.call_count,1);kill.assert_called_once();child.wait.assert_called_once()

    def test_output_bounds_secret_echo_and_arbitrary_helper_errors_are_sanitized(self):
        for output,code in [(b'x'*2049,0),(json.dumps({'echo':TOKEN}).encode(),0),(b'[]',0),(b'',1)]:
            child=Mock(pid=12345,returncode=code);child.poll.return_value=code
            def spawn(*args,**kw):kw['stdout'].write(output);return child
            backend=RemoteMCPBackend(RemoteConnection('https://example.com/mcp',TOKEN))
            with patch('provider.mcp_remote_backend.subprocess.Popen',side_effect=spawn),patch('provider.mcp_remote_backend.os.killpg'):
                with self.assertRaises((ValueError,RuntimeError)) as ctx:backend({'seq':1,'op':'mcp.list'})
                self.assertNotIn(TOKEN,str(ctx.exception));child.wait.assert_called_once()

    def test_schema_normalization_removes_only_cosmetic_titles(self):
        self.assertEqual(without_titles({'title':'x','type':'object','properties':{'a':{'title':'a','type':'string'}}}),{'type':'object','properties':{'a':{'type':'string'}}})
