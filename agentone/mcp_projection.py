"""Read-only MCP catalog projections. Execution continues through mcp_call."""
import hashlib,json,uuid
from . import config
from .lifecycle import LifecycleError

SCHEMA = """
ALTER TABLE tools ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'native';
ALTER TABLE tools ADD COLUMN IF NOT EXISTS source_ref TEXT;
ALTER TABLE tool_versions ADD COLUMN IF NOT EXISTS server_id TEXT;
ALTER TABLE tool_versions ADD COLUMN IF NOT EXISTS remote_name TEXT;
ALTER TABLE tool_versions ADD COLUMN IF NOT EXISTS catalog_sha256 TEXT;
ALTER TABLE external_mcp_calls ADD COLUMN IF NOT EXISTS tool_version_id TEXT REFERENCES tool_versions(id);
DROP INDEX IF EXISTS tools_owner_name;
CREATE UNIQUE INDEX IF NOT EXISTS tools_source_name ON tools(COALESCE(owner_id,''),source,COALESCE(source_ref,''),name);
"""


def sync(con, owner, row):
    """Caller holds the owner lock and commits catalog + projections together."""
    seen=[]
    for tool in row['tools'] or []:
        name=tool['name']
        # Projections are owner-scoped, including builtin servers shared by
        # every tenant user: the same catalog name must not reuse one row
        # across owners, or only the first owner can bind it.
        existing=con.run('''SELECT id FROM tools
            WHERE source='mcp' AND source_ref=:s AND name=:n
              AND owner_id IS NOT DISTINCT FROM :o LIMIT 1''',
            s=row['id'],n=row['name']+'.'+name,o=owner)
        tid=(existing[0][0] if existing else str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            'agentone:mcp:'+str(owner)+':'+row['id']+':'+name)))
        seen.append(tid)
        con.run('''INSERT INTO tools(tenant_id,id,owner_id,source,source_ref,scope,name,description,state)
            VALUES(current_setting('app.tenant_id'),:i,:o,'mcp',:s,'tenant',:n,:d,'ACTIVE')
            ON CONFLICT(id) DO UPDATE SET name=EXCLUDED.name,description=EXCLUDED.description,state='ACTIVE',updated_at=now()''',
            i=tid,o=owner,s=row['id'],n=row['name']+'.'+name,d=tool.get('description') or '')
        schema=tool.get('inputSchema') or {'type':'object','properties':{}}
        payload={'schema':schema,'catalog_sha256':row['catalog_sha256'],'name':name,'description':tool.get('description') or ''}
        checksum=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        latest=con.run('SELECT checksum FROM tool_versions WHERE tool_id=:i ORDER BY seq DESC LIMIT 1',i=tid)
        if latest and latest[0][0]==checksum:continue
        seq=con.run('SELECT COALESCE(MAX(seq),0)+1 FROM tool_versions WHERE tool_id=:i',i=tid)[0][0]
        con.run('''INSERT INTO tool_versions(tenant_id,id,tool_id,seq,execution_mode,tool_kind,input_schema,
            server_id,remote_name,catalog_sha256,checksum,timeout_seconds)
            VALUES(current_setting('app.tenant_id'),:i,:t,:seq,'remote','mcp',CAST(:schema AS jsonb),:s,:n,:h,:checksum,:timeout)''',
            i=str(uuid.uuid4()),t=tid,seq=seq,s=row['id'],n=name,h=row['catalog_sha256'],
            schema=json.dumps(schema),checksum=checksum,timeout=row['timeout_seconds'])
    con.run("""UPDATE tools SET state='OFFLINE',updated_at=now() WHERE owner_id=:o AND source='mcp'
        AND source_ref=:s AND NOT (id=ANY(CAST(:ids AS text[])))""",o=owner,s=row['id'],ids=seen)


def pin(con, owner, row, binding):
    sync(con,owner,row)
    ids=[]
    for name in binding['tools']:
        found=con.run('''SELECT v.id FROM tools t JOIN tool_versions v ON v.tool_id=t.id
            WHERE t.owner_id=:o AND t.source='mcp' AND t.source_ref=:s
            AND v.remote_name=:n AND v.catalog_sha256=:h AND t.state='ACTIVE' AND v.state='ACTIVE'
            ORDER BY v.seq DESC LIMIT 1''',o=owner,s=row['id'],n=name,h=row['catalog_sha256'])
        if not found:raise LifecycleError('MCP 工具投影不可用，请刷新目录')
        ids.append(found[0][0])
    if binding.get('tool_version_ids') or binding.get('catalog_sha256'):
        validate(con,owner,row,binding)
        return dict(binding)
    return {**binding,'tool_version_ids':ids,'catalog_sha256':row['catalog_sha256']}


def validate(con,owner,row,binding):
    if not (binding.get('catalog_sha256') or binding.get('tool_version_ids')):
        return {'pinned':False,'tool_version_ids':[]}
    if (row.get('catalog_sha256')!=binding.get('catalog_sha256')
            or ('name' in row and binding.get('name') is not None and row['name'] != binding['name'])):
        raise LifecycleError('MCP_CATALOG_DRIFT: 目录已变化，请显式刷新绑定并发布新版本')
    ids=binding.get('tool_version_ids')
    if not isinstance(ids,list) or len(ids)!=len(set(ids)) or len(ids)!=len(binding.get('tools') or []):
        raise LifecycleError('MCP_CATALOG_DRIFT: 工具固定版本不完整')
    selected=[]
    for vid in ids:
        r=con.run('''SELECT v.remote_name,v.catalog_sha256 FROM tool_versions v JOIN tools t ON t.id=v.tool_id
            WHERE v.id=:i AND t.owner_id=:o AND t.source='mcp' AND t.source_ref=:s
              AND v.server_id=:s AND v.state='ACTIVE' ''',i=vid,o=owner,s=row['id'])
        if not r or r[0][1]!=binding.get('catalog_sha256'):
            raise LifecycleError('MCP_CATALOG_DRIFT: 工具版本不匹配或无权访问')
        selected.append(r[0][0])
    if set(selected)!=set(binding.get('tools') or []):
        raise LifecycleError('MCP_CATALOG_DRIFT: 工具选择与固定版本不匹配')
    return {'pinned':True,'tool_version_ids':ids}


def remote_version_id(con,owner,binding,name):
    ids=binding.get('tool_version_ids') or []
    if not ids:return None
    rows=con.run('''SELECT v.id FROM tool_versions v JOIN tools t ON t.id=v.tool_id
        WHERE t.owner_id=:o AND v.id=ANY(CAST(:ids AS text[])) AND v.server_id=:s AND v.remote_name=:n''',
        o=owner,ids=ids,s=binding['server_id'],n=name)
    return rows[0][0] if rows else None


def usage(con,owner,tool,days):
    rows=con.run('''SELECT count(*),count(*) FILTER(WHERE c.state='SUCCEEDED'),
        count(*) FILTER(WHERE c.state NOT IN ('SUCCEEDED','STARTED')),
        percentile_cont(0.5) WITHIN GROUP(ORDER BY EXTRACT(EPOCH FROM(c.updated_at-c.created_at))*1000) FILTER(WHERE c.state!='STARTED'),
        percentile_cont(0.95) WITHIN GROUP(ORDER BY EXTRACT(EPOCH FROM(c.updated_at-c.created_at))*1000) FILTER(WHERE c.state!='STARTED'),max(c.created_at),count(*) FILTER(WHERE c.state='STARTED')
        FROM external_mcp_calls c WHERE c.owner_id=:o AND c.server_id=:s
        AND c.tool IN (SELECT remote_name FROM tool_versions WHERE tool_id=:t)
        AND c.created_at>now()-make_interval(days=>:d)''',o=owner,s=tool['source_ref'],t=tool['id'],d=days)[0]
    total,success,failed,p50,p95,last,running=rows
    recent=con.run('''SELECT id,state,tool_version_id,turn_id,created_at FROM external_mcp_calls
        WHERE owner_id=:o AND server_id=:s AND tool IN (SELECT remote_name FROM tool_versions WHERE tool_id=:t)
        AND created_at>now()-make_interval(days=>:d) ORDER BY created_at DESC LIMIT 20''',o=owner,s=tool['source_ref'],t=tool['id'],d=days)
    return {'tool_id':tool['id'],'window_days':days,'source':'mcp','summary':{
        'total_invocations':total,'success_rate':float(success)/(total-running) if total>running else None,
        'duration_ms':{'p50':p50,'p95':p95},'last_invocation_at':last,'samples':total,
        'failed':failed,'running':running},'versions':[],'recent':[{'id':r[0],'state':r[1],'tool_version_id':r[2], 'turn_id':r[3],'created_at':r[4],'outputs':0} for r in recent]}
