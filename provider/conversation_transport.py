"""V2-only bounded context transfer; legacy adapter write limits stay unchanged."""
import hashlib
from .conversation_protocol import CONTEXT_BYTES, decode, validate_context

APPEND = """import os,stat,hashlib,sys
fd=os.open('/workspace',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 src=os.open('conversation-chunk.bin',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
 with os.fdopen(src,'rb') as f:
  assert stat.S_ISREG(os.fstat(f.fileno()).st_mode)
  raw=f.read(24001); assert len(raw)<=24000
 assert hashlib.sha256(raw).hexdigest()==sys.argv[1]
 dst=os.open('agent-input.json',os.O_WRONLY|os.O_APPEND|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
 with os.fdopen(dst,'ab') as f:
  assert stat.S_ISREG(os.fstat(f.fileno()).st_mode)
  assert os.fstat(f.fileno()).st_size+len(raw)<=131072
  f.write(raw)
finally: os.close(fd)
"""
VERIFY = """import os,stat,hashlib,sys
fd=os.open('/workspace/agent-input.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
with os.fdopen(fd,'rb') as f:
 assert stat.S_ISREG(os.fstat(f.fileno()).st_mode)
 raw=f.read(131073); assert len(raw)<=131072
assert hashlib.sha256(raw).hexdigest()==sys.argv[1]
"""


def put_context(instance, adapter, raw, check=lambda: None):
    validate_context(decode(raw, CONTEXT_BYTES))
    check()
    if len(raw) <= 40000:
        adapter.put_file(instance, 'agent-input.json', raw)
        return
    adapter.put_file(instance, 'agent-input.json', b'')
    for offset in range(0, len(raw), 24000):
        check()
        chunk = raw[offset:offset + 24000]
        adapter.put_file(instance, 'conversation-chunk.bin', chunk)
        if instance.exec_run(['python', '-I', '-c', APPEND, hashlib.sha256(chunk).hexdigest()]).exit_code:
            raise ValueError('Conversation context chunk rejected')
    check()
    if instance.exec_run(['python', '-I', '-c', VERIFY, hashlib.sha256(raw).hexdigest()]).exit_code:
        raise ValueError('Conversation context integrity failure')
