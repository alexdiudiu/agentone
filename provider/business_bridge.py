"""Official SDK handshake for one operator-fixed read-only business tool."""
import asyncio,importlib.metadata,json,os,resource,runpy,sys
from pathlib import Path
from mcp import Client,StdioServerParameters

resource.setrlimit(resource.RLIMIT_FSIZE,(65536,65536))
contract=runpy.run_path(str(Path(__file__).with_name('business_contract.py')))

async def invoke(payload):
    request=contract['request'](payload['request']);policy=contract['policy'](payload['policy'])
    params=StdioServerParameters(command=sys.executable,args=['-I','-B',str(Path(__file__).with_name('business_server.py')),str(os.getpid())],
                                 env={'OTEL_SDK_DISABLED':'true','AGENTONE_BUSINESS_POLICY':json.dumps(policy,separators=(',',':'))})
    async with Client(params) as client:
        listing=await client.list_tools()
        if listing.next_cursor or len(listing.tools)!=1 or listing.tools[0].name!='expense_check':raise ValueError('Business catalog drift')
        tool=listing.tools[0];annotations=tool.annotations.model_dump(by_alias=True) if tool.annotations else {}
        if annotations.get('readOnlyHint') is not True or annotations.get('destructiveHint') is not False or annotations.get('openWorldHint') is not False:raise ValueError('Business tool annotations drift')
        schema=tool.input_schema
        if set(schema.get('properties',{}))!={'category','amount_cents'} or set(schema.get('required',[]))!={'category','amount_cents'} or schema['properties']['amount_cents'].get('type')!='integer' or schema['properties']['category'].get('enum')!=['hotel','meal','taxi']:raise ValueError('Business schema drift')
        info={'sdk_version':importlib.metadata.version('mcp'),'protocol_version':client.protocol_version,'server_name':client.server_info.name,'transport':'stdio'}
        if info['sdk_version']!='2.3.0' or info['server_name']!='agentone-business-policy':raise ValueError('Business server identity drift')
        if request['op']=='mcp.list':return info|{'tools':[contract['TOOL']]}
        result=await client.call_tool(request['tool'],request['arguments'])
        if result.is_error:raise ValueError('Business tool failed')
        value=result.structured_content
        if value is None:
            if len(result.content)!=1 or result.content[0].type!='text':raise ValueError('Business response shape')
            value=json.loads(result.content[0].text)
        if type(value) is not dict or value.get('policy_sha256')!=contract['fingerprint'](policy):raise ValueError('Business policy drift')
        return info|{'result':value}

if __name__=='__main__':
    raw=sys.stdin.buffer.read(8193)
    if len(raw)>8192:raise ValueError('Business input limit')
    result=asyncio.run(asyncio.wait_for(invoke(json.loads(raw)),timeout=4))
    raw=json.dumps(result,ensure_ascii=False,separators=(',',':'),allow_nan=False)
    if len(raw.encode())>2048:raise ValueError('Business output limit')
    print(raw)
