"""Durable remote MCP calls using shared sequence tables and immutable publication identity."""
import hashlib
import json
import time
from .agent_domain import packed
from .db import Conflict
from .external_capabilities import last_sequence,ExternalCapabilities
from .harness_bindings import execution_bundle
from .mcp_remote_bindings import BACKENDS
from .mcp_remote_contract import CONNECTION_ID,request as validate_request
from .products import Denied
from .resource_ledger import ResourceLedger


class RemoteMCPCalls:
    kind="mcp_remote"
    validate_request=staticmethod(validate_request)
    def __init__(self,store):self.store=store

    def authorize(self,con,eid,lid):
        ResourceLedger.parent(con,eid,lid)
        execution=con.execute('SELECT * FROM infra_executions WHERE id=?',(eid,)).fetchone()
        from .container_trust import enforce_execution
        enforce_execution(dict(execution))
        bundle=execution_bundle(con,execution)
        if not bundle or not bundle.get('remote_mcp'):raise Denied('Remote MCP is not declared')
        refs=json.loads(execution['request_json'])['_agent'];revision=refs['service_revision_id']
        binding=ExternalCapabilities.binding(con,revision,'mcp_remote')
        if not binding or binding!=refs.get('mcp_remote_binding') or {k:v for k,v in binding.items() if k!='policy_sha256'}!=bundle['remote_mcp']:
            raise Conflict('Remote MCP execution binding changed')
        row=con.execute("SELECT state FROM external_bindings WHERE revision_id=? AND kind='mcp_remote'",(revision,)).fetchone()
        if not row or row['state']!='ACTIVE':raise Denied('Remote MCP binding revoked')
        return BACKENDS[CONNECTION_ID],bundle['remote_mcp']

    def call(self,eid,lid,request,check=lambda:None):
        from .capability_limits import limits
        policy=limits(self.store,eid)
        if policy.version!=2:raise ValueError('Remote MCP requires conversation v2')
        if type(request) is not dict or request.get('op') not in (self.kind+'.list',self.kind+'.call'):raise ValueError('Invalid remote operation')
        wire=request|{'op':request['op'].replace(self.kind+'.','mcp.')};self.validate_request(wire)
        raw=packed(request,4096);digest=hashlib.sha256(raw.encode()).hexdigest();seq=request['seq'];check()
        with self.store.tx() as con:
            backend,binding=self.authorize(con,eid,lid)
            for table in ('capability_calls','managed_resource_calls','managed_tool_calls'):
                if con.execute('SELECT 1 FROM '+table+' WHERE execution_id=? AND seq=?',(eid,seq)).fetchone():raise Conflict('Capability sequence reused across kinds')
            old=con.execute('SELECT * FROM external_calls WHERE execution_id=? AND seq=?',(eid,seq)).fetchone()
            if old:
                if old['request_hash']!=digest:raise Conflict('Capability sequence reused with different request')
                return {'seq':seq,'ok':False,'error':'RESULT_UNKNOWN'} if old['status']=='PENDING' else json.loads(old['response_json'])
            if seq!=last_sequence(con,eid)+1:raise Conflict('Capability sequence must be contiguous')
            if con.execute("SELECT 1 FROM external_calls WHERE execution_id=? AND status='PENDING'",(eid,)).fetchone() or con.execute("SELECT 1 FROM managed_resource_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(eid,)).fetchone() or con.execute("SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(eid,)).fetchone():raise Conflict('Previous capability result is unresolved')
            denied=None
            if wire['op']=='mcp.call' and wire['tool'] not in binding['operations']:denied='TOOL_NOT_ALLOWED'
            if con.execute("SELECT count(*) FROM external_calls WHERE execution_id=? AND kind IN ('mcp','mcp_remote','mcp_business')",(eid,)).fetchone()[0]>=8:denied=denied or 'TOOL_CALL_QUOTA'
            con.execute("INSERT INTO external_calls VALUES(?,?, ?,?,'PENDING','',0,?)",(eid,seq,self.kind,digest,time.time()))
            if denied:
                response={'seq':seq,'ok':False,'error':denied}
                con.execute('UPDATE external_calls SET status=?,response_json=? WHERE execution_id=? AND seq=?',(denied,packed(response),eid,seq))
                self.store.event(con,eid,'CAPABILITY_CALL',packed({'seq':seq,'capability':self.kind,'op':request['op'],'status':denied}))
                return response
        started=time.monotonic();interrupt=None;status='PENDING'
        try:
            check();data=backend(wire,check)
            if wire['op']=='mcp.list':data=data|{'tools':[t for t in data['tools'] if t['name'] in binding['operations']]}
            packed(data,2048);response=data|{'seq':seq,'ok':True};check();status='OK'
        except Exception as error:
            from .dependencies import ProvisionAbort
            if isinstance(error,ProvisionAbort):interrupt=error
            response={'seq':seq,'ok':False,'error':'RESULT_UNKNOWN'}
        with self.store.tx() as con:
            try:self.authorize(con,eid,lid)
            except (Denied,Conflict,ValueError):
                response={'seq':seq,'ok':False,'error':'AUTHORIZATION_CHANGED'}
                if status=='OK':status='AUTHORIZATION_CHANGED'
            duration=round((time.monotonic()-started)*1000)
            con.execute('UPDATE external_calls SET status=?,response_json=?,duration_ms=? WHERE execution_id=? AND seq=?',(status,packed(response,policy.response),duration,eid,seq))
            self.store.event(con,eid,'CAPABILITY_CALL',packed({'seq':seq,'capability':self.kind,'op':request['op'],'status':status,'duration_ms':duration}))
        if interrupt:raise interrupt
        return response
