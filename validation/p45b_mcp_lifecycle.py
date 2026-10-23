"""Run inside release container with --network none; no host mounts or secrets."""
import json,time
from pathlib import Path
from provider.mcp_backend import invoke
from provider.dependencies import ProvisionAbort

def servers():
 found=[]
 for p in Path('/proc').glob('[0-9]*/cmdline'):
  try:args=p.read_bytes().split(b'\0')
  except OSError:continue
  if any(arg.endswith(b'/mcp_server.py') for arg in args):found.append(p.parent.name)
 return found

started=time.monotonic()
def interrupt():
 if servers():raise ProvisionAbort('USER_CANCELED')
try:invoke({'op':'mcp.call','tool':'runtime_info','arguments':{'kind':'vm'}},interrupt)
except ProvisionAbort:pass
else:raise AssertionError('Did not interrupt real stdio subprocess')
assert not servers(),servers()
try:invoke({'op':'mcp.call','tool':'runtime_info','arguments':{'kind':'invalid'}})
except RuntimeError:pass
else:raise AssertionError('Expected real MCP input validation failure')
assert not servers(),servers()
valid=invoke({'op':'mcp.call','tool':'runtime_info','arguments':{'kind':'vm'}})
assert valid['result']['memory_mb']==768
assert not servers(),servers()
print(json.dumps({'passed':True,'real_stdio_interrupted_without_orphan':True,'real_schema_failure_cleaned':True,'subsequent_call_passed':True,'sdk_version':valid['sdk_version'],'protocol_version':valid['protocol_version'],'seconds':round(time.monotonic()-started,3)}))
