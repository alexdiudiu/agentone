"""Atomic local KV calls sharing the v2 sequence ledger; no cached private values."""
import hashlib
import json
import time
from .agent_domain import packed, Quota
from .db import Conflict
from .memory_forget import LedgerUnavailable
from .long_memory import LongMemory, valid_key, revision
from .long_memory_bindings import execution_binding
from .products import require
from .resource_ledger import ResourceLedger


class LongMemoryCalls:
    def __init__(self,store):self.store=store

    def call(self,eid,lid,request):
        from .capability_limits import limits
        policy=limits(self.store,eid)
        if policy.version!=2 or type(request) is not dict:raise ValueError('Long-term Memory requires protocol v2')
        op=request.get('op');operation=op.removeprefix('long_memory.') if type(op) is str else ''
        fields={'seq','op','key'}|({'expected_revision','value'} if operation=='put' else {'expected_revision'} if operation=='delete' else set())
        if operation not in ('get','put','delete') or set(request)!=fields or type(request['seq']) is not int or not 1<=request['seq']<=policy.calls:
            raise ValueError('Invalid long-term Memory request')
        valid_key(request['key'])
        if operation!='get':revision(request['expected_revision'])
        if operation=='put':packed(request['value'],1024)
        digest=hashlib.sha256(packed(request,4096).encode()).hexdigest();seq=request['seq']
        with self.store.tx() as con:
            ResourceLedger.parent(con,eid,lid)
            execution=dict(con.execute('SELECT * FROM infra_executions WHERE id=?',(eid,)).fetchone())
            from .container_trust import enforce_execution
            enforce_execution(execution);require(con,execution['user_id'],'invoke')
            from .harness_bindings import execution_bundle
            bundle=execution_bundle(con,execution);binding,conv=execution_binding(con,execution,bundle)
            owner=execution['user_id'];ns={'id':binding['namespace_id']}
            from .memory_forget import reconcile
            reconcile(con,owner,binding['agent_id'])
            old=con.execute('SELECT * FROM external_calls WHERE execution_id=? AND seq=?',(eid,seq)).fetchone()
            def record():return LongMemory.record(con.execute('SELECT * FROM long_memory_records WHERE namespace_id=? AND key=?',(ns['id'],request['key'])).fetchone(),request['key'])
            if old:
                if old['kind']!='memory_longterm' or old['request_hash']!=digest:raise Conflict('Capability sequence reused with different request')
                response=json.loads(old['response_json'])
                if operation=='get' and response.get('ok'):
                    current=record()
                    if response['observed']!={'revision':current['revision'],'state':current['state']}:
                        return {'seq':seq,'ok':False,'error':'MEMORY_CHANGED'}
                    return {'seq':seq,'ok':True,'record':current}
                return response
            for table in ('capability_calls','managed_resource_calls','managed_tool_calls'):
                if con.execute('SELECT 1 FROM '+table+' WHERE execution_id=? AND seq=?',(eid,seq)).fetchone():raise Conflict('Capability sequence reused across kinds')
            from .external_capabilities import last_sequence
            if seq!=last_sequence(con,eid)+1:raise Conflict('Capability sequence must be contiguous')
            if con.execute("SELECT 1 FROM external_calls WHERE execution_id=? AND status IN ('PENDING','DOWNSTREAM_TIMEOUT','DOWNSTREAM_FAILED','INTERRUPTED')",(eid,)).fetchone() or con.execute("SELECT 1 FROM managed_resource_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(eid,)).fetchone() or con.execute("SELECT 1 FROM managed_tool_calls WHERE execution_id=? AND status IN ('PENDING','UNKNOWN')",(eid,)).fetchone():
                raise Conflict('Previous capability result is unresolved')
            if operation not in binding['operations']:
                response={'seq':seq,'ok':False,'error':'OPERATION_NOT_ALLOWED'};stored=response
            elif operation=='get':
                current=record();response={'seq':seq,'ok':True,'record':current}
                stored={'seq':seq,'ok':True,'observed':{'revision':current['revision'],'state':current['state']}}
            else:
                try:
                    # '!' is forbidden in public idempotency keys: owner and execution receipts cannot collide.
                    receipt=LongMemory(self.store).mutate_in_tx(con,ns,owner,request['key'],operation,request['expected_revision'],
                        '!execution:'+eid+':'+str(seq),request.get('value'),source={'conversation_id':conv['id'],'execution_id':eid})
                    response={'seq':seq,'ok':True,'receipt':receipt}
                except LedgerUnavailable:raise
                except Conflict:response={'seq':seq,'ok':False,'error':'MEMORY_REVISION_CONFLICT'}
                except Quota:response={'seq':seq,'ok':False,'error':'MEMORY_QUOTA'}
                stored=response
            status='OK' if response['ok'] else response['error']
            con.execute("INSERT INTO external_calls VALUES(?,?,'memory_longterm',?,?,?,0,?)",(eid,seq,digest,status,packed(stored),time.time()))
            self.store.event(con,eid,'CAPABILITY_CALL',packed({'seq':seq,'capability':'memory_longterm','op':op,'status':status}))
            return response
