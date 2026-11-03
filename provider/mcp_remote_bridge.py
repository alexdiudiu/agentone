"""Locked SDK helper. Connection comes only from the host over stdin."""
import asyncio
import importlib.metadata
import json
import logging
from pathlib import Path
import resource
import runpy
import sys
import ssl

resource.setrlimit(resource.RLIMIT_FSIZE,(65536,65536))
logging.disable(logging.CRITICAL)
contract=runpy.run_path(str(Path(__file__).with_name('mcp_remote_contract.py')))


async def invoke(payload):
    import httpx2
    from mcp import Client
    from mcp.client.streamable_http import streamable_http_client
    config=payload['connection'];request=contract['request'](payload['request'])
    url=contract['endpoint'](config['url'],config['allow_loopback_http'])
    class BoundedStream(httpx2.AsyncByteStream):
        def __init__(self,stream):self.stream=stream
        async def __aiter__(self):
            count=0
            async for chunk in self.stream:
                count+=len(chunk)
                if count>16384:raise ValueError('Remote HTTP response limit')
                yield chunk
        async def aclose(self):await self.stream.aclose()
    async def fixed_request(req):
        if str(req.url)!=url:raise ValueError('Remote MCP target drift')
    async def bounded_response(response):
        if 300<=response.status_code<400:raise ValueError('Remote MCP redirect rejected')
        response.stream=BoundedStream(response.stream)
    async with httpx2.AsyncClient(headers={'Authorization':'Bearer '+config['token']},trust_env=False,verify=ssl.create_default_context(cadata=config['ca_pem']) if config.get('ca_pem') else True,follow_redirects=False,
                                  timeout=2,event_hooks={'request':[fixed_request],'response':[bounded_response]}) as http:
        async with Client(streamable_http_client(url,http_client=http,max_sse_event_size=16384),read_timeout_seconds=2,
                          input_required_max_rounds=0,cache=None) as client:
            if client.server_info.name!=contract['SERVER_NAME']:raise ValueError('Remote server identity drift')
            listing=await client.list_tools()
            if listing.next_cursor or len(listing.tools)!=len(contract['SCHEMAS']):raise ValueError('Remote catalog drift')
            schemas={}
            for tool in listing.tools:
                annotations=tool.annotations.model_dump(by_alias=True) if tool.annotations else {}
                if annotations.get('readOnlyHint') is not True or annotations.get('destructiveHint') is not False or annotations.get('openWorldHint') is not False:
                    raise ValueError('Remote tool annotation drift')
                if tool.name in schemas:raise ValueError('Duplicate remote tool')
                schemas[tool.name]=contract['without_titles'](tool.input_schema)
            if schemas!=contract['SCHEMAS']:raise ValueError('Remote tool schema drift')
            info={'sdk_version':importlib.metadata.version('mcp'),'protocol_version':client.protocol_version,
                  'server_name':contract['SERVER_NAME'],'transport':'streamable-http','catalog_sha256':contract['CATALOG_SHA256']}
            if request['op']=='mcp.list':return {'tools':[{'name':name,'input_schema':schema} for name,schema in sorted(schemas.items())],**info}
            result=await client.call_tool(request['tool'],request['arguments'])
            if result.is_error:raise ValueError('Remote tool failed')
            value=result.structured_content
            if value is None:
                if len(result.content)!=1 or result.content[0].type!='text':raise ValueError('Invalid remote result')
                value=json.loads(result.content[0].text)
            if type(value) is not dict:raise ValueError('Invalid remote result shape')
            return {'result':value,**info}


if __name__=='__main__':
    try:
        raw=sys.stdin.buffer.read(16385)
        if len(raw)>16384:raise ValueError('Remote helper input limit')
        payload=json.loads(raw)
        result=asyncio.run(asyncio.wait_for(invoke(payload),timeout=4))
        raw=json.dumps(result,ensure_ascii=False,allow_nan=False,separators=(',',':'))
        if len(raw.encode())>2048 or payload['connection']['token'] in raw:raise ValueError('Remote output rejected')
        print(raw)
    except BaseException:
        # Neither arbitrary server bodies nor connection data leave this process.
        print('REMOTE_MCP_FAILED',file=sys.stderr);raise SystemExit(1)
