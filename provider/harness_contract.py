"""Versioned declarations only. A compiled manifest is never a capability token."""
import copy
import hashlib

from .agent_domain import packed
from .capability_limits import V2
from .conversation_protocol import PROTOCOL
from .mcp_catalog import CATALOG_SHA256 as MCP_SHA256
from .model_protocol_v2 import TOOL_CATALOG


class CatalogChanged(ValueError):
    pass


HARNESS = {
    'standard-loop-v1': {'loop_owner': 'platform', 'dependency_profiles': ['stdlib-v1'], 'requires_model': True,
                         'native_operations': {'workspace': ['read_file', 'write_file', 'summarize_csv'],
                                               'memory': ['get', 'put'], 'memory_longterm':['get','put','delete'], 'model': ['call'], 'mcp': ['runtime_info'],'browser':['navigate','extract'],'code_execution':['execute'],'mcp_remote':['runtime_info','workspace_rules'],'knowledge':['search'],'mcp_business':['expense_check']}},
    'byo-python-v2': {'loop_owner': 'agent', 'dependency_profiles': ['stdlib-v1', 'langgraph-v1'], 'requires_model': False,
                      'native_operations': {'workspace': ['read_file', 'write_file', 'summarize_csv'],
                                            'memory': ['get', 'put', 'delete'], 'memory_longterm':['get','put','delete'], 'model': ['call'],
                                            'mcp': ['runtime_info', 'workspace_rules'],'browser':['navigate','extract'],'code_execution':['execute'],'mcp_remote':['runtime_info','workspace_rules'],'knowledge':['search'],'mcp_business':['expense_check']}},
}
CAPABILITIES = {
    'mcp_business': {'implementation_id':'business-policy-mcp-v1','state':'planned','scope':'connection','placement':'host-broker','required_permission':'capability:business_mcp','model_tools':{'expense_check':'business_expense_check'}},
    'knowledge': {'implementation_id':'knowledge-lexical-v1','state':'planned','scope':'owner','placement':'host-broker','required_permission':'capability:knowledge','model_tools':{'search':'knowledge_search'}},
    'workspace': {'implementation_id': 'workspace-local-v1', 'state': 'implemented', 'scope': 'conversation',
                  'placement': 'main-guest', 'model_tools': {'read_file': 'read_file', 'write_file': 'write_file', 'summarize_csv': 'summarize_csv'}},
    'memory': {'implementation_id': 'memory-session-kv-v1', 'state': 'implemented', 'scope': 'conversation',
               'placement': 'host-broker', 'model_tools': {'get': 'memory_get', 'put': 'memory_put'}},
    'model': {'implementation_id': 'model-deepseek-anthropic-v1', 'state': 'implemented', 'scope': 'connection',
              'placement': 'host-broker', 'model_tools': {}, 'required_permission': 'model:deepseek-anthropic-v1'},
    'mcp': {'implementation_id': 'mcp-runtime-docs-v1', 'state': 'implemented', 'scope': 'binding',
            'placement': 'host-broker', 'model_tools': {'runtime_info': 'runtime_info'}, 'native_catalog_sha256': MCP_SHA256},
    'browser': {'implementation_id': 'browser-managed-v1', 'state': 'planned', 'required_permission': 'capability:browser',
                'model_tools':{'navigate':'browser_navigate','extract':'browser_extract'}},
    'code_execution': {'implementation_id': 'code-managed-v1', 'state': 'planned', 'required_permission': 'capability:code','model_tools':{'execute':'code_execute'}},
    'memory_longterm': {'implementation_id': 'memory-user-agent-v1', 'state': 'planned','scope':'owner_agent','placement':'host-broker','operation_permissions':{'get':'memory:read','put':'memory:write','delete':'memory:write'},'model_tools':{'get':'long_memory_get','put':'long_memory_put','delete':'long_memory_delete'}},
    'mcp_remote': {'implementation_id': 'mcp-remote-v1', 'state': 'planned','required_permission':'capability:mcp_remote',
                   'model_tools':{'runtime_info':'remote_runtime_info','workspace_rules':'remote_workspace_rules'}},
}


def digest(value):
    return 'sha256:' + hashlib.sha256(packed(value, 45000).encode()).hexdigest()


def catalog():
    value = {'version': 'agentone-harness-catalog-v1', 'protocol': PROTOCOL, 'harnesses': copy.deepcopy(HARNESS),
             'capabilities': copy.deepcopy(CAPABILITIES), 'model_tool_schemas': copy.deepcopy(TOOL_CATALOG),
             'limits': {'capability_calls': V2.calls, 'model_calls': V2.models, 'mcp_calls': 8, 'standard_tool_calls': 8}}
    return value | {'catalog_sha256': digest(value)}


def compile_manifest(manifest, *, catalog_snapshot=None):
    if type(manifest) is not dict or set(manifest) != {'harness_id', 'protocol', 'dependency_profile', 'catalog_sha256', 'capabilities'}:
        raise ValueError('Invalid Harness declaration fields')
    current = catalog() if catalog_snapshot is None else copy.deepcopy(catalog_snapshot)
    if current.get('catalog_sha256') != digest({k: v for k, v in current.items() if k != 'catalog_sha256'}):
        raise CatalogChanged('Harness capability catalog integrity failed')
    if manifest['catalog_sha256'] != current['catalog_sha256']:
        raise CatalogChanged('Harness capability catalog changed')
    harness_id = manifest['harness_id']
    if type(harness_id) is not str or harness_id not in current['harnesses']:
        raise ValueError('Unknown Harness')
    harness = current['harnesses'][harness_id]
    if manifest['protocol'] != PROTOCOL or manifest['dependency_profile'] not in harness['dependency_profiles']:
        raise ValueError('Harness protocol or dependency profile is incompatible')
    capabilities = manifest['capabilities']
    if type(capabilities) is not list or len(capabilities) > 8:
        raise ValueError('Invalid capability declarations')
    seen, selections, tools = set(), [], set()
    required_permissions = {'invoke'}
    for selected in capabilities:
        if type(selected) is not dict or set(selected) != {'capability_id', 'implementation_id', 'operations'}:
            raise ValueError('Invalid capability selection fields')
        capability_id = selected['capability_id']
        if type(capability_id) is not str or capability_id in seen or capability_id not in current['capabilities']:
            raise ValueError('Unknown or repeated capability')
        seen.add(capability_id)
        capability = current['capabilities'][capability_id]
        if capability['state'] != 'implemented':
            raise ValueError('Capability implementation is not available')
        if selected['implementation_id'] != capability['implementation_id']:
            raise ValueError('Capability implementation version mismatch')
        operations = selected['operations']
        allowed = harness['native_operations'].get(capability_id, [])
        if type(operations) is not list or not operations or len(operations) > 8 or any(type(x) is not str or x not in allowed for x in operations) or len(set(operations)) != len(operations):
            raise ValueError('Capability operation is not supported by Harness')
        if capability.get('required_permission'):
            required_permissions.add(capability['required_permission'])
        for operation in operations:
            if operation in capability.get('operation_permissions',{}):required_permissions.add(capability['operation_permissions'][operation])
            if operation in capability.get('model_tools', {}):
                tools.add(capability['model_tools'][operation])
        selections.append({'capability_id': capability_id, 'implementation_id': capability['implementation_id'], 'operations': sorted(operations)})
    if harness['requires_model'] and 'model' not in seen:
        raise ValueError('Standard Harness requires a model capability')
    if len(tools)>8:raise ValueError('Harness model tool catalog exceeds limit')
    normalized = {k: manifest[k] for k in ('harness_id', 'protocol', 'dependency_profile', 'catalog_sha256')}
    normalized['capabilities'] = sorted(selections, key=lambda x: x['capability_id'])
    return {'binding_state': 'UNRESOLVED', 'manifest': normalized, 'manifest_sha256': digest(normalized),
            'loop_owner': harness['loop_owner'], 'required_permissions': sorted(required_permissions),
            'model_tools': [copy.deepcopy(current['model_tool_schemas'][name]) for name in sorted(tools)],
            'limits': current['limits'] if harness['loop_owner'] == 'platform' else {k: v for k, v in current['limits'].items() if k != 'standard_tool_calls'}}


def from_legacy_policy(policy, loop, dependency_profile):
    """Read-only adapter; never silently drop native operations or change old data."""
    if type(policy) is not dict or set(policy) != {'runtime_kind', 'timeout_seconds', 'memory_operations', 'mcp_tools', 'model'}:
        raise ValueError('Invalid legacy policy')
    if loop not in ('standard', 'byo') or type(policy['model']) is not bool:
        raise ValueError('Invalid legacy Harness')
    if policy['runtime_kind'] not in ('container', 'microvm', 'vm', 'auto') or type(policy['timeout_seconds']) is not int or not 1 <= policy['timeout_seconds'] <= 300:
        raise ValueError('Invalid legacy runtime policy')
    selections = [{'capability_id': 'workspace', 'implementation_id': CAPABILITIES['workspace']['implementation_id'],
                   'operations': ['read_file', 'write_file', 'summarize_csv']}]
    for name, operations in [('memory', policy['memory_operations']), ('mcp', policy['mcp_tools']),
                             ('model', ['call'] if policy['model'] else [])]:
        if type(operations) is not list:
            raise ValueError('Invalid legacy capability operations')
        if operations:
            selections.append({'capability_id': name, 'implementation_id': CAPABILITIES[name]['implementation_id'], 'operations': copy.deepcopy(operations)})
    return compile_manifest({'harness_id': 'standard-loop-v1' if loop == 'standard' else 'byo-python-v2', 'protocol': PROTOCOL,
                             'dependency_profile': dependency_profile, 'catalog_sha256': catalog()['catalog_sha256'], 'capabilities': selections})
