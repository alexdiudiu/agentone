"""Execution-owned managed tools with implementation-pinned candidate targets."""
import hashlib
import json
import time

from .agent_domain import packed
from .db import Conflict
from .harness_contract import digest
from .infra_registry import InfraRegistry
from .managed_resources import ManagedResources
from .products import Denied
from .resource_ledger import ResourceLedger

SCHEMA='''
CREATE TABLE IF NOT EXISTS managed_tool_calls(
 execution_id TEXT NOT NULL REFERENCES infra_executions(id),seq INTEGER NOT NULL,
 op TEXT NOT NULL,request_hash TEXT NOT NULL,resource_id TEXT NOT NULL REFERENCES capability_resource_leases(id),
 status TEXT NOT NULL CHECK(status IN ('PENDING','OK','FAILED','UNKNOWN')),response_json TEXT NOT NULL,
 created_at REAL NOT NULL,PRIMARY KEY(execution_id,seq));
'''


class ManagedTools:
    def __init__(self, store, adapters=None):
        self.store=store
        self.adapters=adapters or {}

    def authorize(self, con, eid, lid, operation, kind='browser'):
        _,binding=ManagedResources.authorized(con,eid,lid,kind)
        if operation not in binding['operations']:
            raise Denied('Managed operation not declared')
        template=InfraRegistry.template(con,binding['template_id'])
        adapter=self.adapters.get((binding['implementation_id'],template['runtime_kind']))
        if adapter is None or adapter.implementation_sha256!=binding['implementation']['adapter_sha256']:
            raise Conflict('Pinned managed adapter unavailable')
        ref=con.execute('SELECT resource_id FROM managed_resource_calls WHERE execution_id=? AND capability_id=? ORDER BY seq LIMIT 1',(eid,kind)).fetchone()
        if not ref:raise Conflict('Acquire managed environment before using tools')
        resource=ResourceLedger.resource(con,ref['resource_id'])
        if resource['execution_id']!=eid or resource['template_id']!=binding['template_id'] or resource['state']!='READY':
            raise Conflict('Managed resource is not ready for this execution')
        resource=resource | ({'browser_policy':binding['browser_policy']} if 'browser_policy' in binding else {})
        if callable(getattr(adapter,'validate_resource',None)):adapter.validate_resource(resource)
        return adapter,resource

    def call(self,eid,lid,request,check=lambda:None):
        from .capability_limits import limits
        policy=limits(self.store,eid)
        if type(request) is not dict or request.get('op') not in ('browser.navigate','browser.extract','code.execute'):
            raise ValueError('Unknown managed tool operation')
        op=request['op'];operation=op.split('.')[1];kind='code_execution' if op=='code.execute' else 'browser'
        expected={'seq','op','source'} if kind=='code_execution' else {'seq','op','target'} if operation=='navigate' else {'seq','op'}
        if set(request)!=expected or type(request['seq']) is not int or not 1<=request['seq']<=policy.calls:
            raise ValueError('Invalid managed tool fields')
        if operation=='navigate' and type(request['target']) is not str:
            raise ValueError('Invalid Browser target')
        if kind=='code_execution':
            from .code_adapter import validate_source
            validate_source(request['source'])
        seq=request['seq'];request_hash='sha256:'+hashlib.sha256(packed(request,policy.request).encode()).hexdigest()
        check()
        with self.store.tx() as con:
            adapter,resource=self.authorize(con,eid,lid,operation,kind)
            policy_denied=False
            if operation=='navigate':
                if callable(getattr(adapter,'validate_target',None)):
                    from .browser_policy import PolicyDenied
                    try:adapter.validate_target(resource,request['target'])
                    except PolicyDenied:policy_denied=True
                elif request['target']!=getattr(adapter,'navigation_target','validation-catalog'):
                    raise ValueError('Browser target is not available in the pinned implementation')
            for table in ('capability_calls','external_calls','managed_resource_calls'):
                if con.execute('SELECT 1 FROM '+table+' WHERE execution_id=? AND seq=?',(eid,seq)).fetchone():
                    raise Conflict('Capability sequence reused across kinds')
            old=con.execute('SELECT * FROM managed_tool_calls WHERE execution_id=? AND seq=?',(eid,seq)).fetchone()
            if old:
                if old['request_hash']!=request_hash:raise Conflict('Capability sequence reused with different request')
                return {'seq':seq,'ok':False,'error':'RESULT_UNKNOWN'} if old['status'] in ('PENDING','UNKNOWN') else json.loads(old['response_json'])
            if kind=='code_execution' and con.execute('SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND resource_id=?',(eid,resource['id'])).fetchone():
                raise Conflict('Code environment permits one execution only')
            from .external_capabilities import last_sequence
            if seq!=last_sequence(con,eid)+1:raise Conflict('Capability sequence must be contiguous')
            if con.execute("SELECT 1 FROM external_calls WHERE execution_id=? AND status='PENDING'",(eid,)).fetchone() or con.execute("SELECT 1 FROM managed_resource_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(eid,)).fetchone() or con.execute("SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(eid,)).fetchone():
                raise Conflict('Previous capability result is unresolved')
            con.execute("INSERT INTO managed_tool_calls VALUES(?,?,?,?,?,'PENDING','',?)",(eid,seq,op,request_hash,resource['id'],time.time()))
            if policy_denied:
                response={'seq':seq,'ok':False,'error':'BROWSER_POLICY_DENIED'}
                con.execute("UPDATE managed_tool_calls SET status='FAILED',response_json=? WHERE execution_id=? AND seq=?",(packed(response,policy.response),eid,seq))
                self.store.event(con,eid,'MANAGED_TOOL_CALL',packed({'seq':seq,'op':op,'resource_id':resource['id'],'status':'FAILED'}))
                return response
        interrupt=None
        try:
            check()
            if kind=='code_execution':result=adapter.execute(resource,request['source'],check=check)
            elif operation=='navigate' and callable(getattr(adapter,'navigate',None)):
                result=adapter.navigate(resource,request['target'])
            else:result=adapter.command(resource,'navigate_fixture' if operation=='navigate' else 'extract_fixture')
            if type(result) is not dict:raise ValueError('Invalid managed result')
            response={'seq':seq,'ok':True,'result':result}
            if kind=='code_execution':
                # JSON escaping can make even bounded guest bytes exceed the mailbox.
                if type(result.get('text')) is not str:raise ValueError('Invalid code output text')
                while len(json.dumps(response,ensure_ascii=False,separators=(',',':')).encode())>policy.response:
                    if not result['text']:raise ValueError('Code result metadata exceeds response limit')
                    result=result|{'text':result['text'][:len(result['text'])//2],'truncated':True}
                    response['result']=result
            packed(response,policy.response)
            check()
            status='OK'
        except Exception as error:
            from .dependencies import ProvisionAbort
            if isinstance(error,ProvisionAbort):interrupt=error
            response={'seq':seq,'ok':False,'error':'INTERRUPTED' if interrupt else 'RESULT_UNKNOWN'}
            status='UNKNOWN'
        with self.store.tx() as con:
            try:self.authorize(con,eid,lid,operation,kind)
            except (Denied,Conflict,ValueError):
                response={'seq':seq,'ok':False,'error':'AUTHORIZATION_CHANGED'}
                if status=='OK':status='FAILED'
            con.execute('UPDATE managed_tool_calls SET status=?,response_json=? WHERE execution_id=? AND seq=?',(status,packed(response,policy.response),eid,seq))
            self.store.event(con,eid,'MANAGED_TOOL_CALL',packed({'seq':seq,'op':op,'resource_id':resource['id'],'status':status}))
        if interrupt:raise interrupt
        return response
