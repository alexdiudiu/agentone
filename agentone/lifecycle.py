"""Owner-scoped lifecycle transitions. No physical deletes or ledger shortcuts."""
import json
import uuid

class LifecycleError(ValueError):
    pass


RESOURCES = {
    'agents': ('platform_agents', 'user_id'),
    'deployments': ('agent_deployments', 'owner_id'),
    'applications': ('customer_applications', 'owner_id'),
    'skills': ('skills', 'owner_id'),
    'knowledge': ('knowledge_documents', 'owner_id'),
    'publications': ('agent_publications', 'owner_id'),
}


def lock_owner(con, owner):
    con.run("SELECT pg_advisory_xact_lock(hashtext(:key))", key='lifecycle:' + owner)


def require_active(con, owner, kind, resource_id):
    table, column = RESOURCES[kind]
    if kind == 'agents':
        condition = "deleted_at IS NULL AND COALESCE(spec->>'_lifecycle_state','ACTIVE')='ACTIVE'"
    else:
        condition = "state='ONLINE'" if kind == 'publications' else "state='ACTIVE'"
    if not con.run(f"SELECT 1 FROM {table} WHERE id=:i AND {column}=:o AND {condition}",
                   i=resource_id, o=owner):
        raise LifecycleError('资源不存在或已下线，请先恢复后重试')


def validate_bindings(con, owner, capabilities):
    for key, table, parent, fk in (
        ('skill_version_ids', 'skill_versions', 'skills', 'skill_id'),
        ('knowledge_version_ids', 'knowledge_versions', 'knowledge_documents', 'document_id'),
    ):
        for vid in (capabilities or {}).get(key, []):
            if not con.run(f"""SELECT 1 FROM {table} v JOIN {parent} p ON p.id=v.{fk}
                WHERE v.id=:v AND p.owner_id=:o AND p.state='ACTIVE' AND v.state='ACTIVE'""",
                           v=vid, o=owner):
                raise LifecycleError('绑定的能力已下线或删除，请解除绑定或恢复能力')


class LifecycleStore:
    def __init__(self, ledger):
        self.ledger = ledger

    def transition(self, owner, kind, resource_id, action, actor):
        if kind not in RESOURCES or action not in ('offline', 'restore', 'delete'):
            raise LifecycleError('不支持的生命周期操作')
        table, column = RESOURCES[kind]
        with self.ledger._tx() as con:
            lock_owner(con, owner)
            state_sql = "CASE WHEN deleted_at IS NOT NULL THEN 'DELETED' ELSE COALESCE(spec->>'_lifecycle_state','ACTIVE') END" if kind == 'agents' else 'state'
            rows = con.run(f"SELECT {state_sql} FROM {table} WHERE id=:i AND {column}=:o FOR UPDATE",
                           i=resource_id, o=owner)
            if not rows:
                raise LifecycleError('资源不存在或无权操作')
            current = rows[0][0]
            if kind == 'publications' and con.run("""SELECT 1 FROM agent_publications p
                JOIN agent_versions v ON v.id=p.version_id WHERE p.id=:i AND v.debug=TRUE""", i=resource_id):
                raise LifecycleError('调试快照不支持正式发布操作；请管理对应调试服务')
            target = ('ONLINE' if kind == 'publications' else 'ACTIVE') if action == 'restore' else ('DELETED' if action == 'delete' else 'OFFLINE')
            if current == 'DELETED':
                raise LifecycleError('资源已删除，不能恢复或重复操作')
            if action == 'delete' and current not in ('OFFLINE', 'DISABLED'):
                raise LifecycleError('请先下线或停用，再删除')
            if kind == 'agents' and action != 'restore':
                condition = "state!='DELETED'" if action == 'delete' else "state IN ('ACTIVE','DEBUG')"
                if con.run(f"SELECT 1 FROM agent_deployments WHERE agent_id=:i AND owner_id=:o AND {condition} LIMIT 1", i=resource_id, o=owner):
                    raise LifecycleError('请先下线所有服务；删除智能体前须删除服务（含调试服务）')
            if kind == 'publications' and action != 'restore':
                if con.run("SELECT 1 FROM agent_deployments WHERE publication_id=:i AND owner_id=:o AND state!='DELETED' LIMIT 1", i=resource_id, o=owner):
                    raise LifecycleError('版本仍被服务引用，请先切换版本或删除服务')
            if action == 'restore' and kind in ('deployments', 'publications'):
                agent = con.run(f'SELECT agent_id FROM {table} WHERE id=:i', i=resource_id)[0][0]
                require_active(con, owner, 'agents', agent)
                if kind == 'deployments':
                    pub = con.run('SELECT publication_id FROM agent_deployments WHERE id=:i', i=resource_id)[0][0]
                    publication = con.run('SELECT state FROM agent_publications WHERE id=:i AND owner_id=:o', i=pub, o=owner)
                    if publication and publication[0][0] == 'DEBUG':
                        target = 'DEBUG'
                    else:
                        if not publication or publication[0][0] != 'ONLINE':
                            raise LifecycleError('请先恢复服务引用的发布版本，再恢复服务')
            if kind == 'deployments' and action == 'offline':
                # Runtime lifecycle controls its sessions: stop idle active sessions and
                # release the Memory instance so another Runtime can bind it.
                active_sessions = con.run(
                    """SELECT s.id FROM agent_sessions s
                        WHERE s.deployment_id=:i AND s.owner_id=:o AND s.state='ACTIVE'
                        FOR UPDATE""", i=resource_id, o=owner)
                for (sid,) in active_sessions:
                    busy = con.run(
                        """SELECT 1 FROM agent_turns t
                           LEFT JOIN ledger_jobs j ON j.id=t.job_id
                            WHERE t.session_id=:s AND (
                              t.state IN ('QUEUED','RUNNING','RECOVERING') OR
                              (j.id IS NOT NULL AND (
                                j.state NOT IN ('SUCCEEDED','FAILED','CANCELLED') OR
                                j.release_state NOT IN ('NONE','RELEASED')))) LIMIT 1""",
                        s=sid)
                    if busy:
                        continue
                    con.run("""UPDATE agent_sessions SET state='CLOSED',closed_at=now()
                                WHERE id=:s AND state='ACTIVE'""", s=sid)
                    con.run("""UPDATE tool_sessions SET state='CLOSED'
                                WHERE agent_session_id=:s AND state='ACTIVE'""", s=sid)
                con.run(
                    """UPDATE memory_instances SET deployment_id=NULL,updated_at=now()
                        WHERE deployment_id=:i AND owner_id=:o""",
                    i=resource_id, o=owner)
            if action == 'delete' and kind in ('agents', 'deployments', 'applications'):
                scope = {'agents':'agent_id', 'deployments':'deployment_id', 'applications':'application_id'}[kind]
                if con.run(f"SELECT 1 FROM agent_sessions WHERE {scope}=:i AND owner_id=:o AND state='ACTIVE' LIMIT 1", i=resource_id, o=owner):
                    raise LifecycleError('还有未关闭会话，请先关闭会话')
                # Product terminals do not prove runtime release. Inspect the ledger too.
                if con.run(f"""SELECT 1 FROM agent_turns t JOIN agent_sessions s ON s.id=t.session_id
                    LEFT JOIN ledger_jobs j ON j.id=t.job_id
                    WHERE s.{scope}=:i AND s.owner_id=:o AND
                    (t.state IN ('QUEUED','RUNNING','RECOVERING') OR
                     (j.id IS NOT NULL AND (j.state NOT IN ('SUCCEEDED','FAILED','CANCELLED')
                      OR j.release_state NOT IN ('NONE','RELEASED')
                      OR (j.runtime_ref IS NOT NULL AND j.release_state!='RELEASED')))) LIMIT 1""", i=resource_id, o=owner):
                    raise LifecycleError('仍有执行或资源回收未完成，请等待后重试')
                # Include child tools independently of the parent turn's terminal state.
                # Older tools have no service/session IDs: conservatively block service
                # deletion while any unscoped tool for that agent remains unreleased.
                if kind in ('deployments', 'applications'):
                    if kind == 'applications':
                        tool_scope = "j.payload->>'application_id'=:i"
                    else:
                        tool_scope = """(j.payload->>'deployment_id'=:i OR
                            j.payload->>'session_id' IN (SELECT id FROM agent_sessions WHERE deployment_id=:i AND owner_id=:o) OR
                            (j.payload->>'deployment_id' IS NULL AND j.payload->>'session_id' IS NULL AND
                             j.payload->>'agent_id' IN (SELECT agent_id FROM agent_deployments WHERE id=:i AND owner_id=:o)))"""
                    if con.run(f"""SELECT 1 FROM ledger_jobs j WHERE j.tenant=:o
                        AND j.kind IN ('code_tool','browser_tool') AND {tool_scope}
                        AND (j.state NOT IN ('SUCCEEDED','FAILED','CANCELLED') OR
                             j.release_state NOT IN ('NONE','RELEASED') OR
                             (j.runtime_ref IS NOT NULL AND j.release_state!='RELEASED')) LIMIT 1""", o=owner, i=resource_id):
                        raise LifecycleError('还有工具任务或工具资源未释放，请等待回收后重试')
                if kind in ('deployments', 'applications'):
                    fk = 'deployment_id' if kind == 'deployments' else 'application_id'
                    if con.run(f'SELECT 1 FROM application_deployments WHERE {fk}=:i LIMIT 1', i=resource_id):
                        raise LifecycleError('还有应用与服务绑定，请先解绑')
            if kind == 'deployments' and action == 'delete':
                con.run("""UPDATE memory_instances SET deployment_id=NULL,updated_at=now()
                            WHERE deployment_id=:i AND owner_id=:o""",
                        i=resource_id, o=owner)
            if action == 'delete' and kind in ('skills', 'knowledge'):
                key, versions, fk = ('skill_version_ids','skill_versions','skill_id') if kind == 'skills' else ('knowledge_version_ids','knowledge_versions','document_id')
                if con.run(f"""SELECT 1 FROM (
                    SELECT capabilities FROM agent_drafts WHERE owner_id=:o
                    UNION ALL SELECT capabilities FROM agent_versions WHERE owner_id=:o
                    ) b JOIN {versions} v ON (b.capabilities->CAST(:key AS text)) ? v.id
                    WHERE v.{fk}=:i LIMIT 1""", o=owner, key=key, i=resource_id):
                    raise LifecycleError('能力仍被草稿或不可变版本引用，不能删除；可保持下线')
            if kind == 'agents' and action == 'delete':
                if con.run('''SELECT 1 FROM ledger_jobs WHERE tenant=:o AND payload->>'agent_id'=:i
                    AND (state NOT IN ('SUCCEEDED','FAILED','CANCELLED')
                      OR release_state NOT IN ('NONE','RELEASED')
                      OR (runtime_ref IS NOT NULL AND release_state!='RELEASED')) LIMIT 1''', o=owner, i=resource_id):
                    raise LifecycleError('智能体还有任务或运行资源未释放')
            if kind == 'agents' and action == 'delete':
                con.run("""UPDATE agent_publications SET state='OFFLINE'
                    WHERE agent_id=:i AND owner_id=:o AND state='ONLINE'""", i=resource_id, o=owner)
            if kind == 'agents':
                con.run("""UPDATE platform_agents SET spec=jsonb_set(spec,'{_lifecycle_state}',to_jsonb(CAST(:s AS text))),
                    deleted_at=CASE WHEN :s='DELETED' THEN now() ELSE deleted_at END
                    WHERE id=:i AND user_id=:o""", s=target, i=resource_id, o=owner)
            else:
                con.run(f'UPDATE {table} SET state=:s WHERE id=:i AND {column}=:o', s=target, i=resource_id, o=owner)
            if kind == 'applications' and action in ('offline', 'delete'):
                con.run("UPDATE application_credentials SET state='REVOKED' WHERE application_id=:i AND state='ACTIVE'", i=resource_id)
            if action == 'delete' and kind in ('skills', 'knowledge'):
                if kind == 'skills':
                    # A reserved, UUID-based tombstone releases UNIQUE(owner_id,name).
                    # Skill creation rejects this prefix, so users cannot occupy it.
                    con.run("UPDATE skills SET name=:n WHERE id=:i AND owner_id=:o",
                            n='__deleted_skill__:' + resource_id, i=resource_id, o=owner)
                # Keep hashes and version IDs for audit.
                con.run(f"UPDATE {table} SET content='' WHERE id=:i", i=resource_id)
                versions, fk = ('skill_versions','skill_id') if kind == 'skills' else ('knowledge_versions','document_id')
                con.run(f"UPDATE {versions} SET state='DELETED',content='' WHERE {fk}=:i", i=resource_id)
                if kind == 'knowledge':
                    self.ledger.enqueue(
                        'knowledge_ingest',
                        {'kind': 'knowledge_ingest', 'action': 'delete_document',
                         'owner_id': owner, 'document_id': resource_id},
                        idempotency_key='kb-delete:' + resource_id,
                        tenant=owner, connection=con)
            # Audit and transition commit together.
            con.run("""INSERT INTO audit_events(id,owner_id,tenant_id,actor,action,resource,detail)
                VALUES(:i,:o,current_setting('app.tenant_id'),:actor,:action,:resource,(:detail)::jsonb)""",
                    i=str(uuid.uuid4()), o=owner, actor=actor,
                    action=kind + '.' + action, resource=kind + ':' + resource_id,
                    detail=json.dumps({'previous_state':current,'state':target}))
            return {'id':resource_id, 'state':target}
