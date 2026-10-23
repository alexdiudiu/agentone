"""Runs only under the locked MCP venv. Stdio protocol is owned by official SDK."""
import asyncio,importlib.metadata,json,os,resource,sys
from pathlib import Path
from mcp import Client,StdioServerParameters

# The helper is not a generic command runner; neither executable nor env is guest-selected.
resource.setrlimit(resource.RLIMIT_FSIZE,(65536,65536))
os.environ['OTEL_SDK_DISABLED']='true'


async def run(request):
    params=StdioServerParameters(command=sys.executable,args=['-I','-B',str(Path(__file__).with_name('mcp_server.py')),str(os.getpid())],env={'OTEL_SDK_DISABLED':'true'})
    async with Client(params) as client:
        listing=await client.list_tools()
        names=sorted(tool.name for tool in listing.tools)
        if names!=['runtime_info','workspace_rules'] or any(not tool.annotations or not tool.annotations.model_dump(by_alias=True).get('readOnlyHint') for tool in listing.tools):raise ValueError('MCP tool catalog drift')
        info={'sdk_version':importlib.metadata.version('mcp'),'protocol_version':client.protocol_version,'server_name':client.server_info.name,'transport':'stdio'}
        if request['op']=='mcp.list':
            return {'tools':[tool.model_dump(mode='json',by_alias=True,exclude_none=True) for tool in listing.tools],**info}
        result=await client.call_tool(request['tool'],request['arguments'])
        if result.is_error:raise ValueError('MCP tool error')
        value=result.structured_content
        if value is None:
            if len(result.content)!=1 or result.content[0].type!='text':raise ValueError('Unexpected MCP result content')
            value=json.loads(result.content[0].text)
        if not isinstance(value,dict):raise ValueError('Unexpected MCP result shape')
        return {'result':value,**info}


if __name__=='__main__':
    raw=sys.stdin.buffer.read(4097)
    if len(raw)>4096:raise ValueError('Bridge request exceeds limit')
    result=asyncio.run(asyncio.wait_for(run(json.loads(raw)),timeout=4))
    text=json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    if len(text.encode())>12000:raise ValueError('Bridge response exceeds limit')
    print(text)
