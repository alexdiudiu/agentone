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


READ_V2 = """import os,stat,base64
fd=os.open('/workspace',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 try: src=os.open('capability-request.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
 except FileNotFoundError: print('null')
 else:
  with os.fdopen(src,'rb') as stream:
   assert stat.S_ISREG(os.fstat(stream.fileno()).st_mode)
   raw=stream.read(65537); assert len(raw)<=65536
  print(base64.b64encode(raw).decode())
finally: os.close(fd)
"""
WRITE_V2 = WRITE.replace('4096','16384')


class Mailbox:
    def __init__(self, store, execution, lease, instance, *, managed_adapters=None):
        from .capabilities import Capabilities
        from .capability_limits import limits
        self.policy=limits(store,execution['id'])
        self.read=READ_V2 if self.policy.version==2 else READ
        self.write=WRITE_V2 if self.policy.version==2 else WRITE
        self.capabilities = Capabilities(store)
        self.execution, self.lease, self.instance = execution, lease, instance
        self.last = None
        self.managed_adapters=managed_adapters or {}

    def poll(self, check=lambda: None):
        result = self.instance.exec_run(['python3', '-I', '-c', self.read])
        if result.exit_code or len(result.output) > (90000 if self.policy.version==2 else 8192):
            raise ValueError('Capability mailbox read rejected')
        if self.policy.version==2:
            from .model_protocol_v2 import decode
            request=None if result.output.strip()==b'null' else decode(base64.b64decode(result.output.strip(),validate=True),self.policy.request)
        else:
            request = json.loads(result.output)
        if request is None:
            return
        # Same immutable file remains until the client publishes the next request.
        canonical = json.dumps(request, sort_keys=True, separators=(',', ':'))
        if canonical == self.last:
            return
        check()
        if isinstance(request,dict) and request.get('op') in ('browser.acquire','browser.navigate','browser.extract','code.acquire','code.execute'):
            if self.policy.version!=2:raise ValueError('Browser requires conversation protocol v2')
            if request['op'] in ('browser.acquire','code.acquire'):
                if set(request)!={'seq','op'}:raise ValueError('Invalid Browser acquire fields')
                from .managed_resources import ManagedResources
                response=ManagedResources(self.capabilities.store,self.managed_adapters).acquire(self.execution['id'],self.lease['id'],{'seq':request['seq'],'capability_id':'code_execution' if request['op']=='code.acquire' else 'browser'})
                check()
            else:
                from .managed_tools import ManagedTools
                response=ManagedTools(self.capabilities.store,self.managed_adapters).call(self.execution['id'],self.lease['id'],request,check)
        elif isinstance(request,dict) and request.get('op')=='knowledge.search':
            from .knowledge_calls import KnowledgeCalls
            response=KnowledgeCalls(self.capabilities.store).call(self.execution['id'],self.lease['id'],request)
        elif isinstance(request,dict) and request.get('op') in ('long_memory.get','long_memory.put','long_memory.delete'):
            from .long_memory_calls import LongMemoryCalls
            response=LongMemoryCalls(self.capabilities.store).call(self.execution['id'],self.lease['id'],request)
        elif isinstance(request,dict) and request.get('op') in ('mcp_business.list','mcp_business.call'):
            from .business_calls import BusinessCalls
            response=BusinessCalls(self.capabilities.store).call(self.execution['id'],self.lease['id'],request,check)
        elif isinstance(request,dict) and request.get('op') in ('mcp_remote.list','mcp_remote.call'):
            from .mcp_remote_calls import RemoteMCPCalls
            response=RemoteMCPCalls(self.capabilities.store).call(self.execution['id'],self.lease['id'],request,check)
        elif isinstance(request,dict) and request.get('op') in ('mcp.list','mcp.call','model.call'):
            from .external_capabilities import ExternalCapabilities
            response = ExternalCapabilities(self.capabilities.store).call(self.execution['id'],self.lease['id'],request,check)
        else:
            response = self.capabilities.call(self.execution['id'], self.lease['id'], request)
        data = json.dumps(response, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()
        if len(data)>self.policy.response:raise ValueError('Capability response exceeds version limit')
        result = self.instance.exec_run(['python3', '-I', '-c', self.write, base64.b64encode(data).decode()])
        if result.exit_code:
            raise ValueError('Capability mailbox response failed')
        self.last = canonical
