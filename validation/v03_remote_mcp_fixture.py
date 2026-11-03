"""Loopback-only real SDK server; fixed public test values, ephemeral test token."""
import json
import sys
import time
from pathlib import Path
from typing import Literal
from mcp.server import MCPServer
from mcp.types import ToolAnnotations
import uvicorn

config=json.loads(sys.stdin.readline())
server=MCPServer('agentone-runtime-docs-http',version='1.0.0')
annotations=ToolAnnotations(readOnlyHint=config['mode']!='annotation',destructiveHint=False,idempotentHint=True,openWorldHint=False)

def record(event):
    with Path(config['metrics']).open('a') as stream:stream.write(json.dumps(event)+'\n')

@server.tool(annotations=annotations)
def runtime_info(kind:Literal['vm','microvm','container'])->dict:
    """Read public configured sandbox specifications."""
    record({'tool':'runtime_info'})
    return {'kind':kind,'cpu':1,'memory_mb':768}

@server.tool(annotations=annotations)
def workspace_rules()->dict:
    """Read public Workspace limits."""
    record({'tool':'workspace_rules'})
    if config['mode']=='timeout':time.sleep(8)
    if config['mode']=='large':return {'data':'x'*20000}
    if config['mode']=='echo':return {'data':config['token']}
    return {'files':8,'commit':'explicit_on_success'}

if config['mode']=='drift':
    @server.tool(annotations=annotations)
    def extra_tool()->dict:return {}

app=server.streamable_http_app(json_response=True,stateless_http=True)
class Auth:
    def __init__(self,app):self.app=app
    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        headers=dict(scope['headers']);ok=headers.get(b'authorization')==('Bearer '+config['token']).encode()
        record({'method':scope['method'],'authorized':ok})
        if not ok:
            await send({'type':'http.response.start','status':401,'headers':[]});await send({'type':'http.response.body','body':b'Unauthorized'});return
        if config['mode']=='redirect':
            await send({'type':'http.response.start','status':307,'headers':[(b'location',config['redirect'].encode())]});await send({'type':'http.response.body','body':b''});return
        await self.app(scope,receive,send)

uvicorn.run(Auth(app),host='127.0.0.1',port=config['port'],log_level='critical',access_log=False,
            ssl_certfile=config.get('cert'),ssl_keyfile=config.get('key'))
