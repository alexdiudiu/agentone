"""Pinned MCP/model bindings, bounded dispatch and durable unknown-result semantics."""
import hashlib,json,time
from .agent_domain import AgentDomain,Missing,Quota,packed
from .db import Conflict
from .mcp_catalog import SERVER_ID,TOOLS,CATALOG_SHA256,arguments

SCHEMA='''
CREATE TABLE IF NOT EXISTS external_bindings(revision_id TEXT NOT NULL REFERENCES agent_service_revisions(id),kind TEXT NOT NULL,policy_json TEXT NOT NULL,policy_sha256 TEXT NOT NULL,state TEXT NOT NULL,PRIMARY KEY(revision_id,kind));
CREATE TABLE IF NOT EXISTS external_calls(execution_id TEXT NOT NULL REFERENCES infra_executions(id),seq INTEGER NOT NULL,kind TEXT NOT NULL,request_hash TEXT NOT NULL,status TEXT NOT NULL,response_json TEXT NOT NULL,duration_ms INTEGER NOT NULL DEFAULT 0,created_at REAL NOT NULL,PRIMARY KEY(execution_id,seq));
'''


def last_sequence(con,eid):
    return con.execute('SELECT coalesce(max(seq),0) FROM (SELECT seq FROM capability_calls WHERE execution_id=? UNION ALL SELECT seq FROM external_calls WHERE execution_id=? UNION ALL SELECT seq FROM managed_resource_calls WHERE execution_id=? UNION ALL SELECT seq FROM managed_tool_calls WHERE execution_id=?)',(eid,eid,eid,eid)).fetchone()[0]


class ExternalCapabilities:
    def __init__(self,store,backend=None):self.store,self.backend=store,backend

    @staticmethod
    def bind(con,owner,revision,kind,policy):
        if kind=='mcp':
            if set(policy)!={'server_id','tools'} or policy['server_id']!=SERVER_ID:raise ValueError('Unknown MCP catalog')
            names=policy['tools']
            if not isinstance(names,list) or not names or len(names)!=len(set(names)) or not set(names)<=set(TOOLS):raise ValueError('Invalid tool allowlist')
            policy={'server_id':SERVER_ID,'tools':sorted(names),'catalog_sha256':CATALOG_SHA256}
        elif kind=='model':
            from .products import require, Denied
            try:require(con,owner,'model:deepseek-anthropic-v1')
            except Denied:raise Missing('Model connection not available for owner')
            if policy!={'connection_id':'deepseek-anthropic-v1'}:raise ValueError('Unknown model connection')
        else:raise ValueError('Unknown capability kind')
        raw=packed(policy);digest=hashlib.sha256(raw.encode()).hexdigest()
        con.execute("INSERT INTO external_bindings VALUES(?,?,?,?,'ACTIVE')",(revision,kind,raw,digest))

    @staticmethod
    def binding(con,revision,kind):
        row=con.execute('SELECT * FROM external_bindings WHERE revision_id=? AND kind=?',(revision,kind)).fetchone()
        return {**json.loads(row['policy_json']),'policy_sha256':row['policy_sha256']} if row else None

    def revoke(self,owner,revision,kind):
        with self.store.tx() as con:
            AgentDomain.owned(con,'agent_service_revisions',revision,owner)
            if not con.execute("UPDATE external_bindings SET state='REVOKED' WHERE revision_id=? AND kind=?",(revision,kind)).rowcount:raise Missing('Binding not found')
        return {'revoked':True}

    def authorize(self,con,eid,lid,kind):
        execution=con.execute('SELECT * FROM infra_executions WHERE id=?',(eid,)).fetchone()
        lease=con.execute('SELECT * FROM runtime_leases WHERE id=? AND execution_id=?',(lid,eid)).fetchone()
        if not execution or execution['state']!='RUNNING' or execution['cancel_requested'] or not lease or lease['state']!='READY' or lease['expires_at']<=time.time():return 'EXECUTION_INACTIVE',None
        from .container_trust import enforce_execution
        enforce_execution(dict(execution))
        refs=json.loads(execution['request_json']).get('_agent',{})
        from .harness_bindings import execution_bundle
        from .products import Denied
        try:execution_bundle(con,execution)
        except Denied:return 'HARNESS_PERMISSION_REVOKED',None
        except (Conflict,ValueError):return 'HARNESS_BINDING_UNAVAILABLE',None
        if refs.get('protocol')=='agentone-conversation-v2':
            from .products import require, Denied
            try:require(con,execution['user_id'],'invoke')
            except Denied:return 'INVOCATION_REVOKED',None
        binding=self.binding(con,refs.get('service_revision_id'),kind)
        if not binding or binding!=refs.get(kind+'_binding'):raise ValueError('Execution capability binding mismatch')
        service=AgentDomain.owned(con,'agent_service_revisions',refs['service_revision_id'],execution['user_id'])
        state=con.execute('SELECT state FROM external_bindings WHERE revision_id=? AND kind=?',(service['id'],kind)).fetchone()[0]
        if state!='ACTIVE':return 'BINDING_REVOKED',binding
        if kind=='model':
            from .products import require, Denied
            try:require(con,execution['user_id'],'model:deepseek-anthropic-v1')
            except Denied:return 'CONNECTION_REVOKED',binding
        if kind=='mcp' and binding['catalog_sha256']!=CATALOG_SHA256:return 'CATALOG_DRIFT',binding
        return None,binding

    def call(self,eid,lid,request,check=lambda:None):
        from .capability_limits import limits
        policy=limits(self.store,eid)
        if not isinstance(request,dict):raise ValueError('Invalid capability request')
        seq,op=request.get('seq'),request.get('op');kind='mcp' if op in ('mcp.list','mcp.call') else 'model' if op=='model.call' else None
        if kind is None or type(seq) is not int or not 1<=seq<=policy.calls:raise ValueError('Invalid capability operation/sequence')
        expected={'seq','op'} if op=='mcp.list' else {'seq','op','tool','arguments'} if op=='mcp.call' else {'seq','op','messages','tools'}
        if not expected<=set(request) or set(request)-expected-({'system'} if kind=='model' else set()):raise ValueError('Invalid capability request fields')
        if op=='mcp.call':arguments(request['tool'],request['arguments'])
        if kind=='model':
            if policy.version==2:
                from .model_protocol_v2 import validate
            else:
                from .model_backend import validate
            validate(request)
        raw=packed(request,policy.request if kind=='model' else 4096);digest=hashlib.sha256(raw.encode()).hexdigest()
        harness=None
        with self.store.tx() as con:
            denial,binding=self.authorize(con,eid,lid,kind)
            if denial=='EXECUTION_INACTIVE':raise Conflict('Execution no longer authorized')
            if kind=='model' and not denial:
                from .harness_bindings import execution_bundle
                execution=con.execute('SELECT * FROM infra_executions WHERE id=?',(eid,)).fetchone()
                harness=execution_bundle(con,execution)
                if harness is None and {tool['name'] for tool in request['tools']} & {'long_memory_get','long_memory_put','long_memory_delete','browser_navigate','browser_extract','code_execute','remote_runtime_info','remote_workspace_rules','knowledge_search','business_expense_check'}:
                    raise ValueError('Managed model tools require an explicit Harness')
                if harness and not {tool['name'] for tool in request['tools']} <= {tool['name'] for tool in harness['model_tools']}:
                    raise ValueError('Model tools exceed the fixed Harness declaration')
            old=con.execute('SELECT * FROM external_calls WHERE execution_id=? AND seq=?',(eid,seq)).fetchone()
            if con.execute('SELECT 1 FROM capability_calls WHERE execution_id=? AND seq=?',(eid,seq)).fetchone():raise Conflict('Capability sequence reused across kinds')
            if con.execute('SELECT 1 FROM managed_resource_calls WHERE execution_id=? AND seq=?',(eid,seq)).fetchone():raise Conflict('Capability sequence reused across kinds')
            if con.execute('SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND seq=?',(eid,seq)).fetchone():raise Conflict('Capability sequence reused across kinds')
            if old:
                if old['request_hash']!=digest:raise Conflict('Capability sequence reused with different request')
                if denial:return {'seq':seq,'ok':False,'error':denial}
                return json.loads(old['response_json']) if old['status']!='PENDING' else {'seq':seq,'ok':False,'error':'RESULT_UNKNOWN'}
            if seq!=last_sequence(con,eid)+1:raise Conflict('Capability sequence must be contiguous')
            if con.execute("SELECT 1 FROM managed_resource_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(eid,)).fetchone():raise Conflict('Previous capability result is unresolved')
            if con.execute("SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(eid,)).fetchone():raise Conflict('Previous capability result is unresolved')
            if policy.version==2 and con.execute("SELECT 1 FROM external_calls WHERE execution_id=? AND status='PENDING'",(eid,)).fetchone():raise Conflict('Previous capability result is unresolved')
            if kind=='model' and policy.version==2:
                refs=json.loads(con.execute('SELECT request_json FROM infra_executions WHERE id=?',(eid,)).fetchone()[0])['_agent']
                for tool in request['tools']:
                    name=tool['name']
                    if name=='runtime_info' and 'runtime_info' not in refs.get('mcp_binding',{}).get('tools',[]):raise ValueError('Model tool not allowed by publication')
                    operation={'memory_get':'get','memory_put':'put'}.get(name)
                    if operation and operation not in refs.get('memory_binding',{}).get('operations',[]):raise ValueError('Model tool not allowed by publication')
            if policy.version==2 and kind=='mcp' and con.execute("SELECT count(*) FROM external_calls WHERE execution_id=? AND kind IN ('mcp','mcp_remote','mcp_business')",(eid,)).fetchone()[0]>=8:denial=denial or 'TOOL_CALL_QUOTA'
            if kind=='model' and con.execute("SELECT count(*) FROM external_calls WHERE execution_id=? AND kind='model'",(eid,)).fetchone()[0]>=policy.models:denial=denial or 'MODEL_CALL_QUOTA'
            if op=='mcp.call' and not denial and request['tool'] not in binding['tools']:denial=denial or 'TOOL_NOT_ALLOWED'
            con.execute("INSERT INTO external_calls VALUES(?,?,?,?,'PENDING','',0,?)",(eid,seq,kind,digest,time.time()))
        started=time.monotonic();response={'seq':seq,'ok':False,'error':denial} if denial else None
        interrupt=None
        if response is None:
            try:
                check()
                from .mcp_backend import invoke as mcp_invoke
                if policy.version==2:
                    from .model_backend_v2 import invoke as model_invoke
                else:
                    from .model_backend import invoke as model_invoke
                data=(self.backend or (mcp_invoke if kind=='mcp' else model_invoke))(request,check)
                if op=='mcp.list':data['tools']=[x for x in data['tools'] if x['name'] in binding['tools']]
                if policy.version==2:
                    if kind=='model':
                        from .model_protocol_v2 import validate_result
                        data=validate_result(data,[tool['name'] for tool in request['tools']])
                    else:packed(data,2048)
                response=({**data,'seq':seq,'ok':True} if policy.version==2 else {'seq':seq,'ok':True,**data})
                packed(response,policy.response)
            except Exception as error:
                from .dependencies import ProvisionAbort
                if isinstance(error,ProvisionAbort):interrupt=error
                response={'seq':seq,'ok':False,'error':'INTERRUPTED' if interrupt else 'DOWNSTREAM_TIMEOUT' if isinstance(error,TimeoutError) else 'DOWNSTREAM_FAILED'}
        with self.store.tx() as con:
            current,_=self.authorize(con,eid,lid,kind)
            if current:response={'seq':seq,'ok':False,'error':current}
            status='OK' if response['ok'] else response['error']
            ms=round((time.monotonic()-started)*1000)
            con.execute('UPDATE external_calls SET status=?,response_json=?,duration_ms=? WHERE execution_id=? AND seq=?',(status,packed(response,policy.response),ms,eid,seq))
            metadata={'seq':seq,'capability':kind,'op':op,'status':status,'duration_ms':ms}
            if kind=='model' and harness:
                metadata['declared_tools']=[tool['name'] for tool in request['tools']]
                metadata['harness_sha256']=harness['binding_sha256']
            if op=='mcp.call':metadata['tool']=request['tool']
            if response['ok']:
                for key in ('sdk_version','protocol_version','server_name','model','usage','transport'):
                    if key in response:metadata[key]=response[key]
            self.store.event(con,eid,'CAPABILITY_CALL',packed(metadata))
        if interrupt:raise interrupt
        return response
