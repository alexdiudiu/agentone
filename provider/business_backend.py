import hashlib,json,os,signal,subprocess,tempfile,time
from pathlib import Path
from .business_contract import policy,fingerprint,request

BACKEND=None

class BusinessBackend:
    def __init__(self,config,python='/opt/mcp-venv/bin/python'):
        self.config=json.loads(json.dumps(policy(config)));self.python=python
    @property
    def public(self):
        files=('business_backend.py','business_bridge.py','business_server.py','business_contract.py')
        return {'connection_id':'business-policy-stdio-v1','policy_id':self.config['policy_id'],'policy_version':self.config['version'],
                'rules_sha256':fingerprint(self.config),'implementation_sha256':hashlib.sha256(b''.join(Path(__file__).with_name(n).read_bytes() for n in files)).hexdigest()}
    def __call__(self,value,check=lambda:None):
        request(value);check();raw=json.dumps({'request':value,'policy':self.config},separators=(',',':')).encode()
        with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
            child=subprocess.Popen([self.python,'-I','-B',str(Path(__file__).with_name('business_bridge.py'))],stdin=subprocess.PIPE,stdout=out,stderr=err,
                                   env={'PATH':'/usr/bin:/bin','OTEL_SDK_DISABLED':'true','PYTHONDONTWRITEBYTECODE':'1'},start_new_session=True)
            try:
                child.stdin.write(raw);child.stdin.close();deadline=time.monotonic()+5
                while child.poll() is None:
                    check()
                    if time.monotonic()>=deadline:raise TimeoutError('Business result unknown')
                    time.sleep(.05)
                if child.returncode:raise RuntimeError('Business MCP unavailable')
                out.seek(0);raw=out.read(2049)
                if len(raw)>2048:raise ValueError('Business output limit')
                result=json.loads(raw);check();return result
            finally:
                try:os.killpg(child.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                child.wait(timeout=1)
