"""Platform-side client for the fixed read-only MCP server.

The server is a fixed stdio JSON-RPC process; neither the script path, command,
environment nor tool catalog is guest-selected.  Calls are bounded and the
client re-validates the read-only catalog before accepting a result.
"""
import json
import os
import subprocess
import sys

SERVER_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           'mcp_server.py')
EXPECTED_TOOLS = ('runtime_info', 'workspace_rules')
TIMEOUT_SECONDS = 4
MAX_OUTPUT_BYTES = 65536


class MCPError(RuntimeError):
    pass


def _payload(tool=None, arguments=None):
    requests = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
         'params': {'protocolVersion': '2024-11-05',
                    'capabilities': {}, 'clientInfo': {
                        'name': 'agentone-platform', 'version': '0.1'}}},
        {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list', 'params': {}},
    ]
    if tool is not None:
        requests.append({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
                         'params': {'name': tool,
                                    'arguments': arguments or {}}})
    return ''.join(json.dumps(item, separators=(',', ':')) + '\n'
                   for item in requests).encode()


def _run(requests):
    proc = subprocess.Popen(
        [sys.executable, '-I', '-B', SERVER_PATH],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd='/tmp', env={'PATH': os.environ.get('PATH', ''),
                         'OTEL_SDK_DISABLED': 'true'})
    try:
        raw, err = proc.communicate(requests, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise MCPError('MCP timeout') from None
    if proc.returncode != 0:
        raise MCPError('MCP server failed') from None
    if len(raw) > MAX_OUTPUT_BYTES or len(err) > MAX_OUTPUT_BYTES:
        raise MCPError('MCP output too large')
    out = {}
    for line in raw.decode(errors='strict').splitlines():
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            raise MCPError('MCP invalid response') from None
        out[item.get('id')] = item
    return out


def catalog():
    responses = _run(_payload())
    listing = responses.get(2) or {}
    if listing.get('error'):
        raise MCPError('MCP tools/list error')
    tools = (listing.get('result') or {}).get('tools') or []
    names = tuple(sorted(tool.get('name') for tool in tools))
    if names != EXPECTED_TOOLS:
        raise MCPError('MCP catalog drift')
    for tool in tools:
        annotations = tool.get('annotations') or {}
        if not annotations.get('readOnlyHint') or annotations.get('destructiveHint'):
            raise MCPError('MCP tool is not read-only')
        if tool.get('inputSchema', {}).get('type') != 'object':
            raise MCPError('MCP input schema invalid')
    return {'server': 'runtime-docs-v1', 'tools': list(names),
            'protocol': ((responses.get(1) or {}).get('result') or {}).get(
                'protocolVersion')}


def call(tool, arguments=None):
    if tool not in EXPECTED_TOOLS:
        raise MCPError('tool not allowed')
    if not isinstance(arguments, dict):
        raise MCPError('arguments must be an object')
    responses = _run(_payload(tool, arguments))
    listing = ((responses.get(2) or {}).get('result') or {}).get('tools') or []
    names = tuple(sorted(item.get('name') for item in listing))
    if names != EXPECTED_TOOLS:
        raise MCPError('MCP catalog drift')
    response = responses.get(3) or {}
    if response.get('error'):
        raise MCPError('MCP call failed')
    result = response.get('result') or {}
    if result.get('isError'):
        raise MCPError('MCP tool error')
    value = result.get('structuredContent')
    if not isinstance(value, dict):
        raise MCPError('MCP result shape invalid')
    return value
