"""Local atomic retrieval. Receipts retain references rather than private excerpts."""
import hashlib,json
from .agent_domain import packed
from .db import Conflict
from .products import require
from .knowledge import Knowledge
from .resource_ledger import ResourceLedger


class KnowledgeCalls:
    def __init__(self,store):self.store=store
    def call(self,eid,lid,request):
        if type(request) is not dict or set(request)!={'seq','op','query'} or request['op']!='knowledge.search' or type(request['seq']) is not int or not 1<=request['seq']<=24:raise ValueError('Invalid knowledge request')
        from .conversation_protocol import text
        text(request['query'],256)
        seq=request['seq'];digest=hashlib.sha256(packed(request,1024).encode()).hexdigest()
        with self.store.tx() as con:
            ResourceLedger.parent(con,eid,lid)
            execution=dict(con.execute('SELECT * FROM infra_executions WHERE id=?',(eid,)).fetchone())
            from .container_trust import enforce_execution
            enforce_execution(execution);require(con,execution['user_id'],'invoke')
            from .harness_bindings import execution_bundle
            bundle=execution_bundle(con,execution)
            if not bundle or not bundle.get('knowledge'):raise Conflict('Knowledge search not declared')
            old=con.execute('SELECT * FROM external_calls WHERE execution_id=? AND seq=?',(eid,seq)).fetchone()
            if old and (old['kind']!='knowledge' or old['request_hash']!=digest):raise Conflict('Capability sequence reused with different request')
            if not old:
                for table in ('capability_calls','managed_resource_calls','managed_tool_calls'):
                    if con.execute('SELECT 1 FROM '+table+' WHERE execution_id=? AND seq=?',(eid,seq)).fetchone():raise Conflict('Capability sequence reused across kinds')
                from .external_capabilities import last_sequence
                if seq!=last_sequence(con,eid)+1:raise Conflict('Capability sequence must be contiguous')
                if any(con.execute('SELECT 1 FROM '+table+" WHERE execution_id=? AND status IN ('PENDING','UNKNOWN','DOWNSTREAM_TIMEOUT','DOWNSTREAM_FAILED','INTERRUPTED')",(eid,)).fetchone() for table in ('external_calls','managed_resource_calls','managed_tool_calls')):raise Conflict('Previous capability result unresolved')
                if con.execute("SELECT count(*) FROM external_calls WHERE execution_id=? AND kind='knowledge'",(eid,)).fetchone()[0]>=8:raise Conflict('Knowledge call quota exceeded')
            result=Knowledge.search(con,execution['user_id'],bundle['knowledge']['versions'],request['query'])
            if not old:
                import time
                receipt={'matches':[{k:m[k] for k in ('version_id','paragraph','content_sha256')} for m in result['matches']]}
                con.execute("INSERT INTO external_calls VALUES(?,?, 'knowledge',?,'OK',?,0,?)",(eid,seq,digest,packed(receipt),time.time()))
                self.store.event(con,eid,'CAPABILITY_CALL',packed({'seq':seq,'capability':'knowledge','op':'knowledge.search','status':'OK','matches':len(result['matches'])}))
            return {'seq':seq,'ok':True,'result':result}
