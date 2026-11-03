"""Owner-scoped, read-only projections of durable runtime facts, never adapter probes."""
import json
import sqlite3
from contextlib import contextmanager
from .agent_domain import AgentDomain,Missing
from .db import Conflict,TERMINAL
from .products import require

LIMIT=100
STATES={'QUEUED','RESERVED','PROVISIONING','CREATING','READY','RUNNING','COLLECTING','SUCCEEDED','FAILED','CANCELED','INTENT','UNKNOWN','RELEASING','CLEANUP_FAILED','RELEASED','ACTIVE','PENDING','OK','DENIED','UNAVAILABLE','TIMED_OUT'}
KINDS={'vm','microvm','container','browser','code','code_execution','memory','memory_longterm','model','mcp','mcp_remote','knowledge','mcp_business'}
OPERATIONS={'get','put','delete','navigate','extract','execute','call','runtime_info','workspace_rules','read_file','write_file','long_memory.get','long_memory.put','long_memory.delete','browser.navigate','browser.extract','code.execute','mcp_remote.call','knowledge.search','mcp_business.call'}


def known(value,allowed):return value if value in allowed else 'OTHER'


def error_code(raw):
    if not raw:return None
    if raw in {'USER_CANCELED','WORKER_STOPPED','LEASE_EXPIRED','EXECUTION_TIMEOUT','JOB_EXIT_NONZERO','WORKER_RESTARTED'}:return raw
    return 'PROVIDER_ERROR' if raw.startswith('PROVIDER_ERROR:') else 'UNCLASSIFIED'


@contextmanager
def snapshot(store):
    # A distinct read-only connection keeps even accidental projection writes from succeeding.
    con=sqlite3.connect('file:'+str(store.path)+'?mode=ro',uri=True,timeout=10);con.row_factory=sqlite3.Row
    try:
        con.execute('PRAGMA query_only=ON');con.execute('BEGIN');yield con
    finally:con.close()


class RuntimeRelations:
    def __init__(self,store):self.store=store
    def turn(self,owner,cid,tid):
        with snapshot(self.store) as con:
            require(con,owner,'invoke')
            c=AgentDomain.owned(con,'conversations',cid,owner)
            turn=AgentDomain.owned(con,'conversation_turns',tid,owner)
            if turn['conversation_id']!=cid:raise Missing('Runtime turn not found')
            execution=con.execute('SELECT * FROM infra_executions WHERE id=? AND user_id=?',(turn['execution_id'],owner)).fetchone()
            if execution is None:raise Missing('Runtime execution not found')
            pub=AgentDomain.owned(con,'conversation_publications',c['publication_id'],owner)
            try:request=json.loads(execution['request_json'])
            except (ValueError,TypeError):request={}
            marker=request.get('_conversation',{}) if type(request) is dict else {}
            # Cleanup deliberately erases request_json; retained table relations remain authoritative.
            request_matches=not marker or marker=={'conversation_id':cid,'turn_id':tid}
            if not request_matches:raise Conflict('Execution conversation binding mismatch')
            frozen=request.get('_harness_main',{}) if type(request) is dict else {}
            if type(frozen) is not dict:frozen={}
            origin=con.execute('SELECT m.deployment_id,m.generation FROM deployment_conversations m JOIN deployments d ON d.id=m.deployment_id WHERE m.conversation_id=? AND m.owner=? AND d.owner=?',(cid,owner,owner)).fetchone()
            main=con.execute('SELECT * FROM runtime_leases WHERE execution_id=? ORDER BY id LIMIT ?',(execution['id'],LIMIT+1)).fetchall()
            children=con.execute('SELECT * FROM capability_resource_leases WHERE execution_id=? ORDER BY created_at,id LIMIT ?',(execution['id'],LIMIT+1)).fetchall()
            totals={};pending={};issues=0
            for label,table in [('main','runtime_leases'),('children','capability_resource_leases')]:
                totals[label]=con.execute('SELECT count(*) FROM '+table+' WHERE execution_id=?',(execution['id'],)).fetchone()[0]
                pending[label]=con.execute('SELECT count(*) FROM '+table+" WHERE execution_id=? AND state!='RELEASED'",(execution['id'],)).fetchone()[0]
                if label=='main':issues+=con.execute("SELECT count(*) FROM runtime_leases WHERE execution_id=? AND (state IN ('UNKNOWN','CLEANUP_FAILED') OR coalesce(cleanup_error,'')!='')",(execution['id'],)).fetchone()[0]
                else:issues+=con.execute("SELECT count(*) FROM capability_resource_leases WHERE execution_id=? AND state IN ('UNKNOWN','CLEANUP_FAILED')",(execution['id'],)).fetchone()[0]
            allocated=sum(totals.values())
            cleanup='ATTENTION' if issues else 'PENDING' if sum(pending.values()) else 'RELEASED' if allocated else 'NOT_ALLOCATED' if execution['state'] in TERMINAL else 'WAITING'
            parent=con.execute('SELECT b.parent_lease_id FROM execution_resource_budgets b JOIN runtime_leases l ON l.id=b.parent_lease_id AND l.execution_id=b.execution_id WHERE b.execution_id=?',(execution['id'],)).fetchone()
            def lease(row,child=False):
                value={k:row[k] for k in ('id','cpu','memory_mb','expires_at')}
                value.update(runtime_kind=known(row['runtime_kind'] if child else row['provider'],KINDS),purpose=known(row['purpose'],KINDS) if child else 'agent',state=known(row['state'],STATES),cleanup_issue=row['state'] in ('UNKNOWN','CLEANUP_FAILED') or (bool(row['cleanup_error']) if not child else False))
                if child:value['parent_lease_id']=parent[0] if parent else None
                value['provider_id']=row['provider_id'] if child else frozen.get('provider_id')
                value['template_id']=row['template_id'] if child else frozen.get('template_id')
                return value
            job=con.execute('SELECT state,exit_code FROM runtime_jobs WHERE execution_id=?',(execution['id'],)).fetchone()
            calls=[];call_count=0
            for table,kind,op in [('capability_calls','memory','op'),('external_calls',None,None),('managed_resource_calls','allocation',None),('managed_tool_calls','managed','op')]:
                call_count+=con.execute('SELECT count(*) FROM '+table+' WHERE execution_id=?',(execution['id'],)).fetchone()[0]
                for r in con.execute('SELECT * FROM '+table+' WHERE execution_id=? ORDER BY seq LIMIT ?',(execution['id'],LIMIT+1)):
                    entry={'seq':r['seq'],'kind':known(r['kind'],KINDS) if kind is None else kind,'status':known(r['status'],STATES),'created_at':r['created_at']}
                    if op:entry['operation']=known(r[op],OPERATIONS)
                    if 'resource_id' in r.keys():
                        owned_resource=con.execute('SELECT id FROM capability_resource_leases WHERE id=? AND execution_id=?',(r['resource_id'],execution['id'])).fetchone()
                        entry['resource_id']=owned_resource[0] if owned_resource else None
                    if 'duration_ms' in r.keys():entry['duration_ms']=r['duration_ms']
                    calls.append(entry)
            calls.sort(key=lambda x:(x['seq'],x['kind']))
            return {'conversation_id':cid,'turn_id':tid,'execution_id':execution['id'],'publication_id':pub['id'],'product_id':pub['product_id'],'version_id':pub['version_id'],
                    'deployment_origin':dict(origin) if origin else None,'execution':{'state':known(execution['state'],STATES),'cancel_requested':bool(execution['cancel_requested']),'has_error':bool(execution['error']),'error_code':error_code(execution['error']),'job':{'state':known(job['state'],STATES),'exit_code':job['exit_code']} if job else None,'created_at':execution['created_at'],'updated_at':execution['updated_at']},
                    'main':[lease(r) for r in main[:LIMIT]],'children':[lease(r,True) for r in children[:LIMIT]],'resources_truncated':totals['main']>LIMIT or totals['children']>LIMIT,
                    'cleanup':{'state':cleanup,'recorded_resources':totals,'unreleased':pending,'issues':issues,'source':'durable_ledger'},'calls':calls[:LIMIT],'call_count':call_count,'calls_truncated':call_count>LIMIT}

    def deployment_conversations(self,owner,ref,*,before=None):
        if before is not None and (type(before) is not int or not 1<=before<2**63):raise ValueError('Invalid conversation cursor')
        with snapshot(self.store) as con:
            require(con,owner,'publish');AgentDomain.owned(con,'deployments',ref,owner)
            rows=con.execute("SELECT m.rowid AS cursor,m.conversation_id,m.generation,c.publication_id,c.state,c.created_at FROM deployment_conversations m JOIN conversations c ON c.id=m.conversation_id WHERE m.deployment_id=? AND m.owner=? AND c.owner=? AND (? IS NULL OR m.rowid<?) ORDER BY m.rowid DESC LIMIT 21",(ref,owner,owner,before,before)).fetchall()
            return {'items':[{k:r[k] for k in ('conversation_id','generation','publication_id','state','created_at')} for r in rows[:20]],'has_more':len(rows)>20,'next_cursor':str(rows[19]['cursor']) if len(rows)>20 else None}
