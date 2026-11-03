"""Host-only fixed connection registry. Production remains empty until configured."""
import hashlib
import json
from .agent_domain import packed
from .db import Conflict
from .mcp_remote_contract import CONNECTION_ID,SCHEMAS
from .products import require

BACKENDS={}
PERMISSION='capability:mcp_remote'


def freeze(con,owner,compiled):
    selected=next((x for x in compiled['manifest']['capabilities'] if x['capability_id']=='mcp_remote'),None)
    if not selected:return None
    from .capability_services import require_enabled
    require_enabled(con,'mcp_remote')
    require(con,owner,PERMISSION)
    backend=BACKENDS.get(CONNECTION_ID)
    if backend is None:raise Conflict('Fixed remote MCP connection unavailable')
    return {'connection':backend.connection.public(),'implementation_sha256':backend.implementation_sha256,'operations':selected['operations']}


def validate(con,owner,bundle,runtime=True):
    selected=next((x for x in bundle['manifest']['capabilities'] if x['capability_id']=='mcp_remote'),None)
    remote=bundle.get('remote_mcp')
    if bool(selected)!=bool(remote) or remote and (remote['operations']!=selected['operations'] or not set(remote['operations'])<=set(SCHEMAS)):
        raise Conflict('Remote MCP declaration mismatch')
    if remote and runtime:
        require(con,owner,PERMISSION)
        if freeze(con,owner,bundle)!=remote:raise Conflict('Pinned remote MCP connection or implementation changed')
    return remote


def bind_conversation(con,revision,remote):
    if not remote:return
    raw=packed(remote)
    con.execute("INSERT INTO external_bindings VALUES(?, 'mcp_remote', ?, ?, 'ACTIVE')",(revision,raw,hashlib.sha256(raw.encode()).hexdigest()))
