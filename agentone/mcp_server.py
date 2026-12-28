#!/usr/bin/env python3
"""Fixed, read-only AgentOne MCP server over stdio JSON-RPC.

This is a real MCP server (initialize / tools/list / tools/call) with only
public, read-only tools.  It has no network, filesystem, credential or command
tool.  The platform client starts it only with a fixed script path and validates
the tool catalog again.
"""
import json
import sys

SERVER_NAME = 'agentone-runtime-docs'
SERVER_VERSION = '1.0.0'
PROTOCOL_VERSION = '2024-11-05'

TOOLS = {
    'runtime_info': {
        'name': 'runtime_info',
        'description': 'Read public configured sandbox specifications.',
        'inputSchema': {
            'type': 'object',
            'properties': {'kind': {'type': 'string',
                                    'enum': ['vm', 'microvm', 'container']}},
            'required': ['kind'],
            'additionalProperties': False,
        },
        'annotations': {'readOnlyHint': True, 'destructiveHint': False,
                        'idempotentHint': True, 'openWorldHint': False},
    },
    'workspace_rules': {
        'name': 'workspace_rules',
        'description': 'Read public Workspace limits.',
        'inputSchema': {'type': 'object', 'properties': {},
                        'additionalProperties': False},
        'annotations': {'readOnlyHint': True, 'destructiveHint': False,
                        'idempotentHint': True, 'openWorldHint': False},
    },
}


def tool_specs(names):
    """Return the selected MCP contracts in runtime context format."""
    return [{'name': name, 'description': TOOLS[name]['description'],
             'input_schema': TOOLS[name]['inputSchema']}
            for name in names if name in TOOLS]


def _result(value):
    return {
        'content': [{'type': 'text',
                     'text': json.dumps(value, ensure_ascii=False,
                                        separators=(',', ':'))}],
        'structuredContent': value,
        'isError': False,
    }


def dispatch(request):
    method = request.get('method')
    params = request.get('params') or {}
    if method == 'initialize':
        return {'protocolVersion': PROTOCOL_VERSION,
                'capabilities': {'tools': {}},
                'serverInfo': {'name': SERVER_NAME, 'version': SERVER_VERSION}}
    if method == 'notifications/initialized':
        return None
    if method == 'tools/list':
        return {'tools': [TOOLS[name] for name in sorted(TOOLS)]}
    if method == 'tools/call':
        name = params.get('name')
        args = params.get('arguments') or {}
        if name not in TOOLS or not isinstance(args, dict):
            raise ValueError('unknown tool or invalid arguments')
        if name == 'runtime_info':
            if set(args) != {'kind'} or args['kind'] not in (
                    'vm', 'microvm', 'container'):
                raise ValueError('invalid runtime kind')
            value = {'kind': args['kind'], **{
                'vm': {'cpu': 1, 'memory_mb': 768, 'disk_gib': 4,
                       'network': 'no_nic'},
                'microvm': {'cpu': 2, 'memory_mb': 2000,
                            'network': 'deny_out'},
                'container': {'cpu': 1, 'memory_mb': 512, 'network': 'none',
                              'byo_agent': False},
            }[args['kind']]}
        else:
            if args:
                raise ValueError('tool takes no arguments')
            value = {'files': 8, 'file_bytes': 32000,
                     'snapshot_bytes': 128000,
                     'commit': 'explicit_on_success'}
        return _result(value)
    raise ValueError('method not found')


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
            if not isinstance(request, dict):
                raise ValueError('invalid request')
            result = dispatch(request)
            if result is None:
                continue
            response = {'jsonrpc': '2.0', 'id': request.get('id'),
                        'result': result}
        except Exception as exc:
            response = {'jsonrpc': '2.0',
                        'id': (request.get('id') if isinstance(
                            locals().get('request'), dict) else None),
                        'error': {'code': -32600, 'message': str(exc)[:200]}}
        sys.stdout.write(json.dumps(response, ensure_ascii=False,
                                    separators=(',', ':')) + '\n')
        sys.stdout.flush()


if __name__ == '__main__':
    main()
