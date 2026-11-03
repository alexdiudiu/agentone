"""Pure validation shared by publications and reusable application definitions."""

def validate_policy(policy):
    if type(policy) is not dict or set(policy)!={'runtime_kind','timeout_seconds','memory_operations','mcp_tools','model'}:
        raise ValueError('Invalid publication policy')
    if policy['runtime_kind'] not in ('vm','microvm','container','auto') or type(policy['timeout_seconds']) is not int or not 1<=policy['timeout_seconds']<=300 or type(policy['model']) is not bool:
        raise ValueError('Invalid runtime policy')
    from .mcp_catalog import TOOLS
    for names,allowed in [(policy['memory_operations'],{'get','put','delete'}),(policy['mcp_tools'],set(TOOLS))]:
        if type(names) is not list or any(type(n) is not str for n in names) or len(names)!=len(set(names)) or not set(names)<=allowed:
            raise ValueError('Invalid capability allowlist')
    return policy
