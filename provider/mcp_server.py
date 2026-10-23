"""Trusted reference MCP server with only public, read-only tools."""
import ctypes,os,signal,sys
ctypes.CDLL(None).prctl(1,signal.SIGKILL)
if os.getppid()!=int(sys.argv[1]):raise SystemExit(1)
from mcp.server import MCPServer
from mcp.types import ToolAnnotations
from typing import Literal

server=MCPServer('agentone-runtime-docs',version='1.0.0')


@server.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False))
def runtime_info(kind:Literal['vm','microvm','container'])->dict:
    """Read public configured sandbox specifications."""
    return {'kind':kind,**{
        'vm':{'cpu':1,'memory_mb':768,'disk_gib':4,'network':'no_nic'},
        'microvm':{'cpu':2,'memory_mb':2000,'network':'deny_out'},
        'container':{'cpu':1,'memory_mb':512,'network':'none','byo_agent':False},
    }[kind]}


@server.tool(annotations=ToolAnnotations(readOnlyHint=True,destructiveHint=False,idempotentHint=True,openWorldHint=False))
def workspace_rules()->dict:
    """Read public Workspace limits."""
    return {'files':8,'file_bytes':32000,'snapshot_bytes':128000,'commit':'explicit_on_success'}


if __name__=='__main__':server.run(transport='stdio')
