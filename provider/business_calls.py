"""Reuse the durable, bounded MCP dispatch protocol with a separate fixed service."""
import json
from .mcp_remote_calls import RemoteMCPCalls
from .business_contract import request
from .db import Conflict
from .products import Denied
from .resource_ledger import ResourceLedger
from .harness_bindings import execution_bundle
from .external_capabilities import ExternalCapabilities

class BusinessCalls(RemoteMCPCalls):
    kind='mcp_business'
    validate_request=staticmethod(request)
    def authorize(self,con,eid,lid):
        ResourceLedger.parent(con,eid,lid)
        execution=con.execute('SELECT * FROM infra_executions WHERE id=?',(eid,)).fetchone()
        from .container_trust import enforce_execution
        enforce_execution(dict(execution))
        bundle=execution_bundle(con,execution)
        if not bundle or not bundle.get('business_mcp'):raise Denied('Business MCP not declared')
        refs=json.loads(execution['request_json'])['_agent'];revision=refs['service_revision_id']
        binding=ExternalCapabilities.binding(con,revision,self.kind)
        if not binding or binding!=refs.get('mcp_business_binding') or {k:v for k,v in binding.items() if k!='policy_sha256'}!=bundle['business_mcp']:
            raise Conflict('Business MCP execution binding changed')
        row=con.execute("SELECT state FROM external_bindings WHERE revision_id=? AND kind='mcp_business'",(revision,)).fetchone()
        if not row or row['state']!='ACTIVE':raise Denied('Business MCP binding revoked')
        from .business_backend import BACKEND
        return BACKEND,bundle['business_mcp']
