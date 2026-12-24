"""Platform-maintained sandbox definitions. Capacity is stored, not enforced.

Only resident Code/Browser use templates in v60. Assignment/lease stays internal.
"""
import hashlib,json,uuid
from . import config
from .lifecycle import LifecycleError,lock_owner

SCHEMA = """
CREATE TABLE IF NOT EXISTS sandbox_templates (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL DEFAULT 'default',
 name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
 scope TEXT NOT NULL DEFAULT 'builtin', state TEXT NOT NULL DEFAULT 'ACTIVE',
 capacity_policy JSONB NOT NULL DEFAULT '{"min_idle":0,"max_instances":0,"prewarm_enabled":false}'::jsonb,
 capacity_revision INT NOT NULL DEFAULT 1, created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS sandbox_template_versions (
 id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL DEFAULT 'default',
 template_id TEXT NOT NULL REFERENCES sandbox_templates(id), seq INT NOT NULL,
 runtime_kind TEXT NOT NULL, tool_kind TEXT NOT NULL, image TEXT NOT NULL,
 resource_profile JSONB NOT NULL, network_policy JSONB NOT NULL,
 idle_ttl_seconds INT NOT NULL DEFAULT 0, checksum TEXT NOT NULL,
 state TEXT NOT NULL DEFAULT 'ACTIVE', created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
 UNIQUE(template_id,seq)
);
ALTER TABLE tool_versions ADD COLUMN IF NOT EXISTS sandbox_template_version_id TEXT REFERENCES sandbox_template_versions(id);
ALTER TABLE tool_sessions ADD COLUMN IF NOT EXISTS sandbox_template_version_id TEXT REFERENCES sandbox_template_versions(id);
"""


def seed(con):
    for kind,image in (('aio',config.CODE_TOOL_IMAGE),
                       ('code',config.CODE_TOOL_IMAGE),
                       ('browser',config.BROWSER_RUNTIME_IMAGE)):
        tid='builtin-'+kind+'-sandbox';vid=tid+'-v1'
        resources={'memory_limit':'512Mi' if kind=='code' else '1Gi',
                   'memory_request':'64Mi' if kind=='code' else '256Mi',
                   'cpu_limit':'1','cpu_request':'100m'}
        # {} means continue to enforce the current platform allowlist, never widen it.
        network={}
        body={'image':image,'resources':resources,'network':network,'idle_ttl_seconds':0,'runtime_kind':'container','tool_kind':kind}
        con.run('''INSERT INTO sandbox_templates(id,tenant_id,name,description)
            VALUES(:i,:t,:n,:d) ON CONFLICT(id) DO NOTHING''',i=tid,t=config.TENANT_ID,
            n=tid,d='平台内置 '+kind+' 隔离环境')
        con.run('''INSERT INTO sandbox_template_versions(id,tenant_id,template_id,seq,runtime_kind,
            tool_kind,image,resource_profile,network_policy,checksum)
            VALUES(:i,:t,:p,1,'container',:k,:img,CAST(:r AS jsonb),CAST(:n AS jsonb),:h)
            ON CONFLICT(id) DO NOTHING''',i=vid,t=config.TENANT_ID,p=tid,k=kind,img=image,
            r=json.dumps(resources),n=json.dumps(network),h=hashlib.sha256(json.dumps(body,sort_keys=True).encode()).hexdigest())
        # Explicit one-time migration; no custom definitions are converted.
        con.run('''UPDATE tool_versions SET sandbox_template_version_id=:v
            WHERE id=:i AND sandbox_template_version_id IS NULL''',v=vid,i='builtin-'+kind+'-v1')
        con.run('''UPDATE tool_sessions s SET sandbox_template_version_id=v.sandbox_template_version_id
            FROM tool_versions v WHERE s.tool_version_id=v.id
            AND v.id=:i AND s.sandbox_template_version_id IS NULL''',i='builtin-'+kind+'-v1')


def enable_catalog_reads(con):
    platform_tenant = con.run("SELECT quote_literal(CAST(:tenant AS text))",
                              tenant=config.TENANT_ID)[0][0]
    con.run(f"""DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM pg_policies WHERE schemaname='public'
            AND tablename='sandbox_templates' AND policyname='builtin_sandbox_read'
        ) THEN
            CREATE POLICY builtin_sandbox_read ON sandbox_templates FOR SELECT
                USING (scope='builtin' AND tenant_id={platform_tenant});
            CREATE POLICY builtin_sandbox_read ON sandbox_template_versions FOR SELECT
                USING (EXISTS (
                    SELECT 1 FROM sandbox_templates t
                    WHERE t.id=sandbox_template_versions.template_id
                      AND t.tenant_id=sandbox_template_versions.tenant_id
                      AND t.scope='builtin'
                      AND t.tenant_id={platform_tenant}
                ));
        END IF;
    END $$;""")


def version(con, vid, *, for_new=False, kind=None):
    if for_new:
        parents = con.run(
            """SELECT t.id FROM sandbox_templates t
               JOIN sandbox_template_versions v ON v.template_id=t.id
               WHERE v.id=:i AND t.scope='builtin'""", i=vid)
        if not parents:
            raise LifecycleError('沙箱模板版本不存在')
        # Serialize admission with the platform template lifecycle without
        # requiring write access to the shared catalog rows.
        con.run("SELECT pg_advisory_xact_lock_shared(hashtext(:k))",
                k='sandbox-template:'+parents[0][0])
    rows=con.run('''SELECT v.id,v.template_id,v.seq,v.runtime_kind,v.tool_kind,v.image,
        v.resource_profile,v.network_policy,v.idle_ttl_seconds,v.checksum,v.state,t.state,t.name
        FROM sandbox_template_versions v JOIN sandbox_templates t ON t.id=v.template_id
        WHERE v.id=:i AND t.scope='builtin' ''',i=vid)
    if not rows:raise LifecycleError('沙箱模板版本不存在')
    r=rows[0]
    if r[10]=='DELETED' or r[11]=='DELETED' or (for_new and (r[10]!='ACTIVE' or r[11]!='ACTIVE')):
        raise LifecycleError('沙箱模板已下线，不能建立新绑定')
    if kind is not None and kind!=r[4]:raise LifecycleError('工具类型与沙箱模板不匹配')
    return dict(zip(('id','template_id','seq','runtime_kind','tool_kind','image','resource_profile',
                     'network_policy','idle_ttl_seconds','checksum','state','template_state','name'),r))


class TemplateStore:
    def __init__(self,ledger):self.ledger=ledger
    def list(self):
        with self.ledger._tx() as con:
            rows=con.run("SELECT id,name,description,state,capacity_policy,capacity_revision FROM sandbox_templates WHERE state!='DELETED' ORDER BY name")
            result=[]
            for r in rows:
                versions=con.run('SELECT id FROM sandbox_template_versions WHERE template_id=:i ORDER BY seq DESC',i=r[0])
                result.append({'id':r[0],'name':r[1],'description':r[2],'state':r[3],
                    'capacity_policy':r[4],'capacity_revision':r[5],'capacity_applied':False,
                    'execution_enabled':config.SANDBOX_TEMPLATES,
                    'versions':[version(con,x[0]) for x in versions]})
        return result
    def impact(self,tid):
        with self.ledger._tx() as con:
            if not con.run('SELECT 1 FROM sandbox_templates WHERE id=:i',i=tid):raise LifecycleError('模板不存在')
            refs=[]
            for label,sql in (
                ('tool_version', '''SELECT v.id,v.tool_id,v.state FROM tool_versions v JOIN sandbox_template_versions t ON t.id=v.sandbox_template_version_id WHERE t.template_id=:i'''),
                ('tool_session', '''SELECT s.id,s.agent_session_id,s.state FROM tool_sessions s JOIN sandbox_template_versions t ON t.id=s.sandbox_template_version_id WHERE t.template_id=:i''')):
                refs += [{'kind':label,'id':r[0],'name':r[1],'state':r[2]} for r in con.run(sql,i=tid)]
        return {'id':tid,'references':refs,'can_delete':not refs,'reference_count':len(refs),'capacity_applied':False}
    def capacity(self,tid,policy,expected_revision,actor):
        if not isinstance(policy,dict) or set(policy)!={'min_idle','max_instances','prewarm_enabled'}:
            raise LifecycleError('容量策略需包含 min_idle、max_instances、prewarm_enabled')
        lo,hi=policy['min_idle'],policy['max_instances']
        if type(lo) is not int or type(hi) is not int or not 0<=lo<=hi<=1000 or type(policy['prewarm_enabled']) is not bool:
            raise LifecycleError('容量范围应为 0–1000，且 min_idle 不大于 max_instances')
        if type(expected_revision) is not int:raise LifecycleError('expected_revision 必须为整数')
        with self.ledger._tx() as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",k='sandbox-template:'+tid)
            rows=con.run('''UPDATE sandbox_templates SET capacity_policy=CAST(:p AS jsonb),capacity_revision=capacity_revision+1
                WHERE id=:i AND state!='DELETED' AND capacity_revision=:r RETURNING capacity_revision''',i=tid,p=json.dumps(policy),r=expected_revision)
            if not rows:raise LifecycleError('模板不存在或容量版本已变化，请刷新')
            self._audit(con,actor,'capacity',tid,{'capacity_policy':policy,'capacity_applied':False})
        return {'id':tid,'capacity_revision':rows[0][0],'capacity_policy':policy,'capacity_applied':False}
    def create_version(self,tid,definition,actor):
        if not isinstance(definition,dict):raise LifecycleError('模板定义必须为对象')
        from . import tool_gateway
        kind=definition.get('tool_kind')
        expected={'code':config.CODE_TOOL_IMAGE,'browser':config.BROWSER_RUNTIME_IMAGE}
        if kind not in expected or definition.get('image')!=expected[kind] or definition.get('runtime_kind','container')!='container':
            raise LifecycleError('v60 仅允许平台内置 Code/Browser 容器镜像')
        resources=definition.get('resource_profile') or {}
        if not isinstance(resources,dict) or set(resources)!={'memory_limit','memory_request','cpu_limit','cpu_request'} or not all(tool_gateway._size(x) for x in resources.values()):
            raise LifecycleError('资源配置必须包含有效的 CPU 与内存 request/limit')
        network=definition.get('network_policy') or {}
        if not isinstance(network,dict) or set(network)-{'allow_hosts'} or ('allow_hosts' in network and (not isinstance(network['allow_hosts'],list) or not all(isinstance(x,str) and tool_gateway._HOST.fullmatch(x) for x in network['allow_hosts']))):
            raise LifecycleError('网络配置格式无效')
        ttl=definition.get('idle_ttl_seconds',0)
        if type(ttl) is not int or not 0<=ttl<=86400:raise LifecycleError('空闲 TTL 必须为 0–86400 秒')
        canonical={'runtime_kind':'container','tool_kind':kind,'image':expected[kind],
                   'resource_profile':resources,'network_policy':network,'idle_ttl_seconds':ttl}
        checksum=hashlib.sha256(json.dumps(canonical,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        with self.ledger._tx() as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",k='sandbox-template:'+tid)
            if not con.run("SELECT 1 FROM sandbox_templates WHERE id=:i AND scope='builtin' AND state='ACTIVE' FOR UPDATE",i=tid):
                raise LifecycleError('模板不存在或已下线')
            kinds=con.run('SELECT tool_kind FROM sandbox_template_versions WHERE template_id=:i LIMIT 1',i=tid)
            if kinds and kinds[0][0]!=kind:raise LifecycleError('模板类型不能改变')
            seq=con.run('SELECT COALESCE(MAX(seq),0)+1 FROM sandbox_template_versions WHERE template_id=:i',i=tid)[0][0]
            vid=str(uuid.uuid4())
            con.run('''INSERT INTO sandbox_template_versions(id,tenant_id,template_id,seq,runtime_kind,tool_kind,image,resource_profile,network_policy,idle_ttl_seconds,checksum)
                VALUES(:i,:tenant,:t,:seq,'container',:k,:img,CAST(:r AS jsonb),CAST(:n AS jsonb),:ttl,:h)''',i=vid,tenant=config.TENANT_ID,t=tid,seq=seq,k=kind,img=expected[kind],r=json.dumps(resources),n=json.dumps(network),ttl=ttl,h=checksum)
            self._audit(con,actor,'version',tid,{'version_id':vid,'checksum':checksum})
            return version(con,vid)

    def transition(self,tid,action,actor):
        if action not in ('offline','restore','delete'):raise LifecycleError('不支持的模板操作')
        with self.ledger._tx() as con:
            con.run("SELECT pg_advisory_xact_lock(hashtext(:k))",k='sandbox-template:'+tid)
            rows=con.run("SELECT state FROM sandbox_templates WHERE id=:i FOR UPDATE",i=tid)
            if not rows or rows[0][0]=='DELETED':raise LifecycleError('模板不存在或已删除')
            if action=='delete':
                # Any immutable version reference protects history; no physical removal.
                if rows[0][0]!='OFFLINE':raise LifecycleError('请先下线模板')
                if con.run('''SELECT 1 FROM tool_versions v JOIN sandbox_template_versions t ON t.id=v.sandbox_template_version_id WHERE t.template_id=:i
                    UNION ALL SELECT 1 FROM tool_sessions s JOIN sandbox_template_versions t ON t.id=s.sandbox_template_version_id WHERE t.template_id=:i LIMIT 1''',i=tid):
                    raise LifecycleError('模板仍被工具版本或会话引用，不能删除')
            target={'offline':'OFFLINE','restore':'ACTIVE','delete':'DELETED'}[action]
            con.run('UPDATE sandbox_templates SET state=:s WHERE id=:i',s=target,i=tid)
            self._audit(con,actor,action,tid,{'state':target})
        return {'id':tid,'state':target,'capacity_applied':False}
    @staticmethod
    def _audit(con,actor,action,tid,detail):
        con.run('''INSERT INTO audit_events(id,owner_id,actor,action,resource,detail)
            VALUES(:i,:o,:a,:act,:r,CAST(:d AS jsonb))''',i=str(uuid.uuid4()),o=actor['id'],a=actor['username'],act='sandbox_template.'+action,r=tid,d=json.dumps(detail))
