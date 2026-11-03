"""Host-selected remote connection; bounded official SDK subprocess, no guest config."""
from dataclasses import dataclass,field
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import tempfile
import time

from .mcp_remote_contract import CONNECTION_ID,CATALOG_SHA256,endpoint,request as validate_request


@dataclass(frozen=True)
class RemoteConnection:
    url:str=field(repr=False)
    token:str=field(repr=False)
    allow_loopback_http:bool=field(default=False,repr=False)
    ca_pem:str|None=field(default=None,repr=False)

    def __post_init__(self):
        endpoint(self.url,self.allow_loopback_http)
        if self.ca_pem is not None and (type(self.ca_pem) is not str or len(self.ca_pem.encode())>8192):raise ValueError('Invalid host MCP CA')
        if type(self.token) is not str or not re.fullmatch(r'[A-Za-z0-9._~-]{16,256}',self.token):raise ValueError('Invalid host MCP credential')

    def public(self):
        return {'connection_id':CONNECTION_ID,'endpoint_sha256':hashlib.sha256(self.url.encode()).hexdigest(),'catalog_sha256':CATALOG_SHA256,'ca_sha256':hashlib.sha256(self.ca_pem.encode()).hexdigest() if self.ca_pem else None}


class RemoteMCPBackend:
    def __init__(self,connection,python='/opt/mcp-venv/bin/python'):
        if not isinstance(connection,RemoteConnection):raise ValueError('Host connection required')
        self.connection=connection;self.python=python

    @property
    def implementation_sha256(self):
        sources=[Path(__file__).read_bytes(),Path(__file__).with_name('mcp_remote_bridge.py').read_bytes(),Path(__file__).with_name('mcp_remote_contract.py').read_bytes()]
        return 'sha256:'+hashlib.sha256(b''.join(sources)).hexdigest()

    def __call__(self,request,check=lambda:None):
        validate_request(request)
        payload={'request':request,'connection':{'url':self.connection.url,'token':self.connection.token,'allow_loopback_http':self.connection.allow_loopback_http,'ca_pem':self.connection.ca_pem}}
        raw=json.dumps(payload,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()
        if len(raw)>16384:raise ValueError('Remote MCP request limit')
        check()
        env={'PATH':'/usr/bin:/bin','OTEL_SDK_DISABLED':'true','PYTHONDONTWRITEBYTECODE':'1'}
        with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
            child=subprocess.Popen([self.python,'-I','-B',str(Path(__file__).with_name('mcp_remote_bridge.py'))],stdin=subprocess.PIPE,stdout=out,stderr=err,env=env,start_new_session=True)
            try:
                child.stdin.write(raw);child.stdin.close()
                deadline=time.monotonic()+5
                while child.poll() is None:
                    check()
                    if time.monotonic()>=deadline:raise TimeoutError('Remote MCP result unknown')
                    time.sleep(.05)
                if child.returncode:raise RuntimeError('Remote MCP result unavailable')
                out.seek(0);data=out.read(2049)
                if len(data)>2048 or self.connection.token.encode() in data:raise ValueError('Remote MCP output rejected')
                result=json.loads(data)
                if type(result) is not dict:raise ValueError('Remote MCP output rejected')
                check()
                return result
            finally:
                # No helper or descendant survives cancellation, timeout or malformed output.
                try:os.killpg(child.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                child.wait(timeout=1)
