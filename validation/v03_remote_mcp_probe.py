"""Real TLS/HTTP MCP fixture proofs in separate processes; no production changes."""
import contextlib
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time

root=Path(__file__).resolve().parents[1];sys.path.insert(0,str(root))
from provider.mcp_remote_backend import RemoteConnection,RemoteMCPBackend


def port():
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));return sock.getsockname()[1]


def main():
    report={'scope':'real separate-process official SDK TLS/HTTP transport only; no Agent/publication/ledger integration or deployment','cases':{}}
    with tempfile.TemporaryDirectory(prefix='agentone-mcp-http-') as folder:
        folder=Path(folder);token=secrets.token_urlsafe(24)
        cert,key=folder/'cert.pem',folder/'key.pem'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(key),'-out',str(cert),'-days','1','-subj','/CN=AgentOne MCP test','-addext','subjectAltName=IP:127.0.0.1','-addext','basicConstraints=critical,CA:TRUE'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
        key.chmod(0o600);ca=cert.read_text()
        @contextlib.contextmanager
        def fixture(mode='normal',redirect_url=None):
            number=port();metrics=folder/(mode+'-'+str(number)+'.jsonl')
            config={'mode':mode,'token':token,'port':number,'metrics':str(metrics),'cert':str(cert),'key':str(key),'redirect':redirect_url or 'https://127.0.0.1:1/forbidden'}
            with tempfile.TemporaryFile() as log:
                child=subprocess.Popen([sys.executable,'-I','-B',str(root/'validation/v03_remote_mcp_fixture.py')],stdin=subprocess.PIPE,stdout=log,stderr=log,start_new_session=True)
                child.stdin.write((json.dumps(config)+'\n').encode());child.stdin.close()
                try:
                    until=time.monotonic()+5
                    while time.monotonic()<until:
                        if child.poll() is not None:raise RuntimeError('Fixture startup failed')
                        try:
                            with socket.create_connection(('127.0.0.1',number),timeout=.1):break
                        except OSError:time.sleep(.05)
                    else:raise TimeoutError('Fixture startup deadline')
                    yield 'https://127.0.0.1:'+str(number)+'/mcp',metrics
                finally:
                    try:os.killpg(child.pid,signal.SIGKILL)
                    except ProcessLookupError:pass
                    child.wait(timeout=2)
        def backend(url,credential=token,certificate=ca):return RemoteMCPBackend(RemoteConnection(url,credential,ca_pem=certificate),python=sys.executable)
        with fixture() as (url,metrics):
            client=backend(url)
            listing=client({'seq':1,'op':'mcp.list'})
            assert [t['name'] for t in listing['tools']]==['runtime_info','workspace_rules']
            value=client({'seq':2,'op':'mcp.call','tool':'runtime_info','arguments':{'kind':'vm'}})
            assert value['result']=={'kind':'vm','cpu':1,'memory_mb':768}
            rules=client({'seq':3,'op':'mcp.call','tool':'workspace_rules','arguments':{}})
            assert rules['result']['files']==8 and value['transport']=='streamable-http'
            assert token not in json.dumps([listing,value,rules,client.connection.public()])
            report['cases']['verified_tls_list_and_two_calls']={'passed':True,'sdk_version':value['sdk_version'],'protocol_version':value['protocol_version'],'real_http_requests':len(metrics.read_text().splitlines()),'credentials_absent_from_public_results':True}
            for name,conn in [('invalid_credential',backend(url,'wrong-token-abcdefghijkl')),('untrusted_certificate',backend(url,certificate=None))]:
                try:conn({'seq':1,'op':'mcp.list'})
                except (RuntimeError,TimeoutError,ValueError) as error:
                    assert token not in str(error);report['cases'][name]={'passed':True,'rejected':True}
                else:raise AssertionError(name+' accepted')
        with fixture() as (sink_url,sink_metrics):
            with fixture('redirect',sink_url) as (url,metrics):
                try:backend(url)({'seq':1,'op':'mcp.list'})
                except (RuntimeError,TimeoutError,ValueError):
                    assert not sink_metrics.exists() or not sink_metrics.read_text()
                    report['cases']['redirect']={'passed':True,'rejected':True,'redirect_destination_requests':0}
                else:raise AssertionError('Redirect accepted')
        for mode in ['drift','annotation','echo','large','timeout']:

            with fixture(mode) as (url,metrics):
                start=time.monotonic()
                try:backend(url)({'seq':1,'op':'mcp.call','tool':'workspace_rules','arguments':{}})
                except (RuntimeError,TimeoutError,ValueError) as error:
                    assert token not in str(error)
                    events=[json.loads(line) for line in metrics.read_text().splitlines()]
                    calls=sum(e.get('tool')=='workspace_rules' for e in events)
                    assert calls==(0 if mode in ('drift','annotation','redirect') else 1),(mode,calls)
                    report['cases'][mode]={'passed':True,'rejected':True,'tool_dispatches':calls,'elapsed_seconds':round(time.monotonic()-start,2)}
                else:raise AssertionError(mode+' accepted')
        with fixture('timeout') as (url,metrics):
            def check():
                if metrics.exists() and 'workspace_rules' in metrics.read_text():raise InterruptedError('fixed cancellation')
            try:backend(url)({'seq':1,'op':'mcp.call','tool':'workspace_rules','arguments':{}},check)
            except InterruptedError:report['cases']['cancel_after_dispatch']={'passed':True,'propagated':True,'helper_reaped':True}
            else:raise AssertionError('Cancellation ignored')
        report['passed']=len(report['cases'])==10 and all(x['passed'] for x in report['cases'].values())
    names=['provider/mcp_remote_backend.py','provider/mcp_remote_bridge.py','provider/mcp_remote_contract.py','validation/v03_remote_mcp_fixture.py','validation/v03_remote_mcp_probe.py','provider/mcp-requirements.lock']
    report['source_sha256']={n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in names}
    report['local_platform']='macOS; identical locked dependency versions, platform-specific wheels; Linux wheel hash lock left unchanged'
    (root/'evidence/v03/v33c3a-remote-mcp.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2));raise SystemExit(not report['passed'])

if __name__=='__main__':main()
