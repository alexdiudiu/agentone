"""Fixed trusted stdio MCP server. No guest-selected commands, network or writes."""
import ctypes,json,os,signal,sys
from pathlib import Path
import runpy
from typing import Literal
from mcp.server import MCPServer
from mcp.types import ToolAnnotations

ctypes.CDLL(None).prctl(1,signal.SIGKILL)
if os.getppid()!=int(sys.argv[1]):raise SystemExit(1)
contract=runpy.run_path(str(Path(__file__).with_name('business_contract.py')))
config=contract['policy'](json.loads(os.environ['AGENTONE_BUSINESS_POLICY']))
server=MCPServer('agentone-business-policy',version='1.0.0')

@server.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False))
def expense_check(category:Literal['hotel','meal','taxi'],amount_cents:int)->dict:
    """Check against configured expense policy; does not approve or pay."""
    contract['request']({'seq':1,'op':'mcp.call','tool':'expense_check','arguments':{'category':category,'amount_cents':amount_cents}})
    limit=config['limits_cents'][category]
    return {'policy_id':config['policy_id'],'policy_version':config['version'],'policy_sha256':contract['fingerprint'](config),
            'category':category,'amount_cents':amount_cents,'limit_cents':limit,'currency':'CNY',
            'status':'OVER_LIMIT' if amount_cents>limit else 'WITHIN_LIMIT','action':'CHECK_ONLY'}

if __name__=='__main__':server.run(transport='stdio')
