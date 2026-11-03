from .db import Conflict
from .products import require

def freeze(con,owner,compiled):
    selected=next((x for x in compiled['manifest']['capabilities'] if x['capability_id']=='mcp_business'),None)
    if not selected:return None
    from .capability_services import require_enabled
    from . import business_backend
    require_enabled(con,'mcp_business');require(con,owner,'capability:business_mcp')
    if business_backend.BACKEND is None:raise Conflict('Fixed business MCP connection unavailable')
    return business_backend.BACKEND.public|{'operations':selected['operations']}

def validate(con,owner,bundle,*,runtime=True):
    selected=next((x for x in bundle['manifest']['capabilities'] if x['capability_id']=='mcp_business'),None)
    binding=bundle.get('business_mcp')
    if bool(selected)!=bool(binding):raise Conflict('Business MCP declaration mismatch')
    if binding and runtime:
        from .harness_contract import CAPABILITIES
        if CAPABILITIES['mcp_business']['state']!='implemented' or freeze(con,owner,bundle)!=binding:raise Conflict('Pinned business MCP connection changed')
    return binding

def bind_conversation(con,revision,binding):
    if binding:
        import hashlib
        from .agent_domain import packed
        raw=packed(binding)
        con.execute("INSERT INTO external_bindings VALUES(?, 'mcp_business', ?, ?, 'ACTIVE')",(revision,raw,hashlib.sha256(raw.encode()).hexdigest()))
