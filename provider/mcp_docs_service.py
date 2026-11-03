"""Platform-owned read-only MCP service. Values derive from pinned runtime configuration."""
import json
import os
from pathlib import Path
from typing import Literal


def main():
    from mcp.server import MCPServer
    from mcp.types import ToolAnnotations
    import uvicorn
    config=json.loads(Path(os.environ['AGENTONE_MCP_CONFIG']).read_text())
    if set(config)!={'port','token','cert','key','profiles'} or type(config['port']) is not int or not 1024<=config['port']<=65535:raise ValueError('Invalid host MCP configuration')
    import re
    if type(config['token']) is not str or not re.fullmatch(r'[A-Za-z0-9._~-]{16,256}',config['token']):raise ValueError('Invalid service credential')
    if type(config['profiles']) is not dict or set(config['profiles'])!={'container','microvm','vm'}:raise ValueError('Pinned host profile snapshot required')
    for kind,p in config['profiles'].items():
        if set(p)!={'runtime_kind','cpu','memory_mb','network_policy','profile_ref'} or p['runtime_kind']!=kind or any(type(p[k]) is not int or p[k]<1 for k in ('cpu','memory_mb')):raise ValueError('Invalid pinned profile')
    server=MCPServer('agentone-runtime-docs-http',version='1.0.0')
    annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False)
    @server.tool(annotations=annotations)
    def runtime_info(kind:Literal['vm','microvm','container'])->dict:
        """Read pinned main environment specifications, not live capacity or user content."""
        profile=config['profiles'][kind]
        return {k:profile[k] for k in ('runtime_kind','cpu','memory_mb','network_policy','profile_ref')}|{'kind':kind}
    @server.tool(annotations=annotations)
    def workspace_rules()->dict:
        """Read public Workspace limits and explicit commit semantics."""
        return {'files':8,'max_file_bytes':32000,'max_snapshot_bytes':128000,'commit':'explicit_on_success','scope':'conversation'}
    app=server.streamable_http_app(json_response=True,stateless_http=True)
    class Auth:
        def __init__(self,application):self.application=application
        async def __call__(self,scope,receive,send):
            if scope['type']=='http':
                import secrets
                token=dict(scope['headers']).get(b'authorization',b'')
                if not secrets.compare_digest(token,('Bearer '+config['token']).encode()):
                    await send({'type':'http.response.start','status':401,'headers':[]})
                    await send({'type':'http.response.body','body':b'Unauthorized'});return
            await self.application(scope,receive,send)
    uvicorn.run(Auth(app),host='127.0.0.1',port=config['port'],log_level='warning',access_log=False,
                ssl_certfile=config['cert'],ssl_keyfile=config['key'])


if __name__=='__main__':main()
