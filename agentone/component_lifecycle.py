"""Component lifecycle and complete, owner-scoped dependency reports.

Normal OFFLINE drains existing consumers; DISABLED/revocation remains separate.
Logical deletion never deletes memory, storage, runtime or immutable history.
"""
import json
import uuid
from .lifecycle import LifecycleError, lock_owner

TABLES = {
    'models': ('model_connections', 'model_connection_id'),
    'memory-instances': ('memory_instances', 'memory_instance_id'),
    'tools': ('tools', 'tool_version_ids'),
    'mcp': ('mcp_servers', 'mcp_external'),
    'skills': ('skills', 'skill_version_ids'),
    'knowledge': ('knowledge_documents', 'knowledge_version_ids'),
}


def _resource(con, owner, kind, rid, *, lock=False):
    if kind not in TABLES:
        raise LifecycleError('不支持的组件类型')
    table = TABLES[kind][0]
    name_column = 'title' if kind == 'knowledge' else 'name'
    rows = con.run(f'SELECT id,{name_column},state FROM {table} WHERE id=:i AND owner_id=:o' +
                   (' FOR UPDATE' if lock else ''), i=rid, o=owner)
    if not rows or rows[0][2] == 'DELETED':
        raise LifecycleError('组件不存在或无权访问；平台内置组件由平台维护')
    return {'id': rows[0][0], 'name': rows[0][1], 'state': rows[0][2]}


def references(con, owner, kind, rid):
    """All rows are fetched before counting; no LIMIT can hide deletion blockers."""
    refs = []
    def add(label, sql, *, blocks_delete=True, **params):
        for row in con.run(sql, o=owner, i=rid, **params):
            refs.append({'kind': label, 'id': row[0], 'name': str(row[1] or row[0]),
                         'state': str(row[2] or ''), 'blocks_delete': bool(row[3]) if len(row)>3 else blocks_delete})
    if kind in ('models', 'memory-instances'):
        column = TABLES[kind][1]
        add('service_revision', f'''SELECT r.id,d.name,r.action,{"(r.generation=d.generation AND d.state!='DELETED')" if kind=='models' else 'TRUE'} FROM agent_service_revisions r
            JOIN agent_deployments d ON d.id=r.deployment_id
            WHERE r.owner_id=:o AND r.{column}=:i''')
        add('session', f'''SELECT s.id,s.title,s.state,{"(s.state='ACTIVE')" if kind=='models' else 'TRUE'} FROM agent_sessions s
            JOIN agent_service_revisions r ON r.id=s.service_revision_id
            WHERE s.owner_id=:o AND r.owner_id=:o AND r.{column}=:i''')
        if kind == 'models':
            for table, label in (('agent_drafts','draft'),('agent_versions','agent_version')):
                add(label, f'''SELECT id,agent_id,'REFERENCED' FROM {table}
                    WHERE owner_id=:o AND model_connection_id=:i''',blocks_delete=False)
            add('memory_instance', "SELECT id,name,state FROM memory_instances WHERE owner_id=:o AND model_connection_id=:i AND state!='DELETED'")
            add('candidate', 'SELECT deployment_id,deployment_id,\'CANDIDATE\' FROM service_candidates WHERE owner_id=:o AND model_connection_id=:i',blocks_delete=False)
            if con.run("SELECT to_regclass('knowledge_versions') IS NOT NULL")[0][0]:
                add('knowledge_version', '''SELECT v.id,d.title,v.state,(v.state='ACTIVE' AND d.state!='DELETED') FROM knowledge_versions v
                JOIN knowledge_documents d ON d.id=v.document_id
                WHERE d.owner_id=:o AND v.embedding_connection_id=:i''')
        else:
            for table in ('memory_items','memory_facts'):
                add(table, f"SELECT id,id,state FROM {table} WHERE owner_id=:o AND memory_instance_id=:i")
    else:
        if kind == 'mcp':
            condition = "capabilities->'mcp_external' @> CAST(:binding AS jsonb)"
            params = {'binding': json.dumps([{'server_id': rid}])}
        else:
            version_table, fk = {'tools':('tool_versions','tool_id'),
                                 'skills':('skill_versions','skill_id'),
                                 'knowledge':('knowledge_versions','document_id')}[kind]
            key = TABLES[kind][1]
            condition = f"EXISTS (SELECT 1 FROM {version_table} v WHERE v.{fk}=:i AND (capabilities->CAST(:key AS text)) ? v.id)"
            params = {'key': key}
        for table,label in (('agent_drafts','draft'),('agent_versions','agent_version')):
            add(label, f"SELECT id,agent_id,'REFERENCED' FROM {table} WHERE owner_id=:o AND {condition}", **params)
        if kind == 'tools':
            add('tool_session', '''SELECT s.id,s.agent_session_id,s.state FROM tool_sessions s
                JOIN tool_versions v ON v.id=s.tool_version_id
                WHERE s.owner_id=:o AND v.tool_id=:i''')
    return refs


class ComponentStore:
    def __init__(self, ledger):
        self.ledger = ledger

    def impact(self, owner, kind, rid):
        with self.ledger._tx() as con:
            resource = _resource(con, owner, kind, rid)
            refs = references(con, owner, kind, rid)
        return {**resource, 'kind': kind, 'references': refs,
                'reference_count': len(refs), 'can_delete': not any(r['blocks_delete'] for r in refs),
                'offline_behavior': '停止新绑定，已有使用方排空；不释放文件、记忆或运行资源',
                'delete_behavior': '仅逻辑删除；模型仅历史引用不阻断，当前依赖仍阻断；文件、记忆和历史记录保留'}

    def transition(self, owner, kind, rid, action, actor, expected_state=None):
        if action not in ('offline','restore','delete'):
            raise LifecycleError('action 必须为 offline、restore 或 delete')
        # Skills/documents already have content/index lifecycle implementations.
        if kind in ('skills','knowledge'):
            from .lifecycle import LifecycleStore
            return LifecycleStore(self.ledger).transition(owner, kind, rid, action, actor)
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            resource = _resource(con, owner, kind, rid, lock=True)
            if expected_state is not None and resource['state'] != expected_state:
                raise LifecycleError('组件状态已变化，请刷新影响清单后重试')
            if kind == 'tools' and con.run("SELECT 1 FROM tools WHERE id=:i AND source='mcp'",i=rid):
                raise LifecycleError('MCP 投影只读，请管理源 MCP 服务')
            refs = references(con, owner, kind, rid)
            if action == 'delete':
                if resource['state'] not in ('OFFLINE','DISABLED'):
                    raise LifecycleError('请先下线，再删除')
                if any(r['blocks_delete'] for r in refs):
                    raise LifecycleError('仍有草稿、历史版本、会话或数据引用，不能删除；请查看影响清单')
            if action == 'restore' and kind == 'memory-instances':
                rows = con.run('''SELECT m.engine,c.state FROM memory_instances m
                    LEFT JOIN model_connections c ON c.id=m.model_connection_id AND c.owner_id=m.owner_id
                    WHERE m.id=:i AND m.owner_id=:o''', i=rid, o=owner)
                if rows[0][0] == 'mem0' and rows[0][1] != 'ACTIVE':
                    raise LifecycleError('请先恢复 Memory 抽取模型连接')
            target = {'offline':'OFFLINE','restore':'ACTIVE','delete':'DELETED'}[action]
            table = TABLES[kind][0]
            extra = ",secret_ciphertext=NULL,secret_ref='none'" if kind=='models' and action=='delete' else ''
            params = dict(s=target,i=rid,o=owner)
            if action=='delete' and kind in ('tools','memory-instances','mcp'):
                extra += ',name=:tombstone'
                params['tombstone']='__deleted_component__:'+rid
                if kind=='mcp':extra += ',auth_ciphertext=NULL'
            con.run(f'UPDATE {table} SET state=:s{extra} WHERE id=:i AND owner_id=:o', **params)
            con.run('''INSERT INTO audit_events(id,owner_id,actor,action,resource,detail)
                VALUES(:id,:o,:a,:act,:r,CAST(:d AS jsonb))''',id=str(uuid.uuid4()),o=owner,a=actor,
                act='component.'+action,r=kind+':'+rid,
                d=json.dumps({'previous_state':resource['state'],'state':target,'reference_count':len(refs),'name':resource['name']}))
        return {'id':rid,'state':target,'reference_count':len(refs),'resources_released':False}
