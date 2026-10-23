"""Fixed bounded guest mailbox over existing trusted control adapters."""
import base64
import json

READ = """import os,stat,json
fd=os.open('/workspace',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 try: src=os.open('capability-request.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
 except FileNotFoundError: print('null')
 else:
  with os.fdopen(src,'rb') as stream:
   assert stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
   raw=stream.read(4097); assert len(raw)<=4096
  print(json.dumps(json.loads(raw),ensure_ascii=False))
finally: os.close(fd)
"""
WRITE = """import os,sys,base64
raw=base64.b64decode(sys.argv[1],validate=True); assert len(raw)<=4096
fd=os.open('/workspace',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 out=os.open('capability-response.tmp',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
 with os.fdopen(out,'wb') as stream: stream.write(raw)
 os.replace('capability-response.tmp','capability-response.json',src_dir_fd=fd,dst_dir_fd=fd)
finally: os.close(fd)
"""


class Mailbox:
    def __init__(self, store, execution, lease, instance):
        from .capabilities import Capabilities
        self.capabilities = Capabilities(store)
        self.execution, self.lease, self.instance = execution, lease, instance
        self.last = None

    def poll(self, check=lambda: None):
        result = self.instance.exec_run(['python3', '-I', '-c', READ])
        if result.exit_code or len(result.output) > 8192:
            raise ValueError('Capability mailbox read rejected')
        request = json.loads(result.output)
        if request is None:
            return
        # Same immutable file remains until the client publishes the next request.
        canonical = json.dumps(request, sort_keys=True, separators=(',', ':'))
        if canonical == self.last:
            return
        check()
        if isinstance(request,dict) and request.get('op') in ('mcp.list','mcp.call','model.call'):
            from .external_capabilities import ExternalCapabilities
            response = ExternalCapabilities(self.capabilities.store).call(self.execution['id'],self.lease['id'],request,check)
        else:
            response = self.capabilities.call(self.execution['id'], self.lease['id'], request)
        data = json.dumps(response, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
        result = self.instance.exec_run(['python3', '-I', '-c', WRITE, base64.b64encode(data).decode()])
        if result.exit_code:
            raise ValueError('Capability mailbox response failed')
        self.last = canonical
