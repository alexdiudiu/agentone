"""v59 service candidates, release preflight and owner-scoped execution evidence."""
import hashlib
import json
import uuid

from provider.task_ledger import _effective_tenant

from .lifecycle import lock_owner, require_active, LifecycleError as ProductError


def failure_explanation(state, error='', tools=None):
    """Keep termination separate from provenance; unknown causes stay unknown."""
    text = str(error or '').lower()
    termination = 'CANCELLED' if state == 'CANCELLED' else 'TIMEOUT' if any(
        word in text for word in ('timeout', 'timed out', 'deadline', '超时')) else None
    if state not in ('FAILED', 'CANCELLED'):
        return {'source': None, 'termination': termination, 'summary': '无失败', 'needs_review': False}
    categories = [
        ('POLICY', ('forbidden', 'unauthorized', 'not authorized', 'denied', 'quota', 'revoked', 'allowlist', 'budget', 'permission', 'loop approval', 'tool approval', '审批', '授权')),
        ('INPUT', ('invalid input', 'invalid json', 'input required', 'invalid request', '输入')),
        ('MODEL', ('model connection', 'model provider', 'model call', 'anthropic', 'openai', '模型')),
        ('TOOL', ('tool runtime', 'mcp', 'tool invocation', 'browser', '工具')),
        ('SUPPLY', ('imagepull', 'unschedulable', 'pod readiness', 'capacity', 'runtime start', 'provision', '供给')),
        ('AGENT', ('traceback', 'syntaxerror', 'agent error', 'agent failed', 'exit code', 'agent turn failed')),
    ]
    source = next((kind for kind, words in categories if any(w in text for w in words)), None)
    if source is None and any(t.get('status') in ('FAILED', 'ERROR') for t in tools or []):
        source = 'TOOL'
    labels = {'INPUT':'输入','AGENT':'Agent','MODEL':'模型','TOOL':'工具','POLICY':'策略','SUPPLY':'供给'}
    return {'source': source, 'termination': termination,
            'summary': (labels[source] + '相关失败') if source else '原因待归因，请结合执行证据核对',
            'needs_review': source is None, 'basis': 'error_and_tool_evidence' if source else 'insufficient_evidence'}


class GovernanceStore:
    def __init__(self, product):
        self.product, self.ledger = product, product.ledger

    def _service(self, con, owner, deployment_id):
        rows = con.run("""SELECT agent_id,generation FROM agent_deployments
                          WHERE id=:d AND owner_id=:o AND tenant_id=:t AND state='ACTIVE' FOR UPDATE""",
                       d=deployment_id,o=owner,t=_effective_tenant())
        if not rows:
            raise ProductError('active service not found')
        require_active(con,owner,'agents',rows[0][0])
        return rows[0]

    def candidate(self, owner, deployment_id):
        if not self.product.get_deployment(owner,deployment_id):
            raise ProductError('service not found')
        with self.ledger._tx() as con:
            rows = con.run("""SELECT source_version_id,shadow_agent_id,model_connection_id,revision,updated_at
                              FROM service_candidates WHERE deployment_id=:d AND owner_id=:o""", d=deployment_id,o=owner)
        if not rows:
            return None
        r=rows[0]
        return dict(deployment_id=deployment_id,source_version_id=r[0],shadow_agent_id=r[1],
                    model_connection_id=r[2],revision=r[3],updated_at=r[4],
                    restrictions=['独立会话与文件','不继承线上模型凭据','不启用长期记忆/知识/技能/外部MCP/Browser'])

    def save_candidate(self, owner, deployment_id, source_version_id, model_connection_id, expected_revision):
        with self.ledger._tx() as con:
            lock_owner(con,owner)
            agent_id,_generation=self._service(con,owner,deployment_id)
            source=con.run("SELECT runtime_kind,model_connection_id FROM agent_versions WHERE id=:v AND agent_id=:a AND owner_id=:o AND debug=FALSE",
                           v=source_version_id,a=agent_id,o=owner)
            if not source:
                raise ProductError('candidate source version not found')
            self.product._require_model_connection(con,owner,model_connection_id)
            if not model_connection_id:
                raise ProductError('select a separate test model connection')
            online=con.run("""SELECT r.model_connection_id FROM agent_service_revisions r JOIN agent_deployments d
                            ON d.id=r.deployment_id AND d.generation=r.generation WHERE d.id=:d""",d=deployment_id)
            if model_connection_id == (online[0][0] if online else None) or model_connection_id == source[0][1]:
                raise ProductError('candidate must use a separate test model connection')
            current=con.run('SELECT shadow_agent_id,revision FROM service_candidates WHERE deployment_id=:d FOR UPDATE',d=deployment_id)
            revision=current[0][1] if current else 0
            if type(expected_revision) is not int or revision != expected_revision:
                raise ProductError('candidate changed; refresh before editing')
            if current:
                shadow=current[0][0]
            else:
                if not self.product.check_quota(owner,'agents',connection=con):
                    raise ProductError('agent quota exceeded')
                shadow=str(uuid.uuid4())
                con.run("""INSERT INTO platform_agents(id,user_id,name,runtime_kind,spec)
                           VALUES(:i,:o,'候选隔离环境',:k,(:s)::jsonb)""",i=shadow,o=owner,k=source[0][0],
                        s=json.dumps({**{k:v for k,v in (con.run('SELECT spec FROM platform_agents WHERE id=:a',a=agent_id)[0][0] or {}).items() if k in ('template','image')},'_candidate_of':deployment_id}))
            con.run("""INSERT INTO service_candidates(deployment_id,owner_id,source_version_id,shadow_agent_id,model_connection_id)
                       VALUES(:d,:o,:v,:a,:m) ON CONFLICT(deployment_id) DO UPDATE SET
                       source_version_id=EXCLUDED.source_version_id,model_connection_id=EXCLUDED.model_connection_id,
                       revision=service_candidates.revision+1,updated_at=now()""",d=deployment_id,o=owner,v=source_version_id,a=shadow,m=model_connection_id)
        return self.candidate(owner,deployment_id)

    def debug_candidate(self, owner, deployment_id):
        candidate=self.candidate(owner,deployment_id)
        if not candidate:
            raise ProductError('save a candidate first')
        with self.ledger._tx() as con:
            lock_owner(con,owner)
            self._service(con,owner,deployment_id)
            self.product._require_model_connection(con,owner,candidate['model_connection_id'])
            online=con.run("SELECT model_connection_id FROM agent_service_revisions WHERE deployment_id=:d ORDER BY generation DESC LIMIT 1",d=deployment_id)
            if not candidate['model_connection_id'] or (online and online[0][0]==candidate['model_connection_id']):
                raise ProductError('candidate test model is no longer separate')
        source=self.product.get_version(owner,candidate['source_version_id'])
        caps={'_candidate_isolated':True,'memory':{'session':True,'long_term':False,'auto_extract':False},
              'tools':{'code':bool((source.get('capabilities') or {}).get('tools',{}).get('code')),'browser':False},
              'loop':(source.get('capabilities') or {}).get('loop') or {}}
        if caps['tools']['code']:
            caps['tool_version_ids']=['builtin-code-v1']
        self.product.save_draft(owner,candidate['shadow_agent_id'],source['mode'],source['runtime_kind'],
            system_prompt=source['system_prompt'],source=source['source'],dependency_profile=source['dependency_profile'],
            model_connection_id=candidate['model_connection_id'],capabilities=caps,
            image_ref=source.get('image_ref'),image_digest=source.get('image_digest'))
        result=self.product.debug_session(owner,candidate['shadow_agent_id'])
        return {**result,'candidate_revision':candidate['revision'],'source_version_id':source['id']}

    def preflight(self, owner, deployment_id, publication_id=None, version_id=None, **binding):
        deployment=self.product.get_deployment(owner,deployment_id)
        if not deployment:
            raise ProductError('service not found')
        checks=[]
        with self.ledger._tx() as con:
            lock_owner(con,owner)
            agent_id,generation=self._service(con,owner,deployment_id)
            if version_id:
                target=con.run("SELECT id FROM agent_versions WHERE id=:v AND owner_id=:o AND agent_id=:a AND debug=FALSE",v=version_id,o=owner,a=agent_id)
            else:
                target=con.run("SELECT version_id FROM agent_publications WHERE id=:p AND owner_id=:o AND agent_id=:a AND state='ONLINE'",
                               p=publication_id,o=owner,a=agent_id)
            if not target:
                return {'allowed':False,'checks':[{'code':'PUBLICATION','state':'BLOCKED','message':'有效发布不存在'}], 'diff':[], 'generation':generation}
            deployment['active_version_id']=con.run('SELECT active_version_id FROM agent_deployments WHERE id=:d',d=deployment_id)[0][0]
            current=con.run("SELECT model_connection_id,memory_instance_id FROM agent_service_revisions WHERE deployment_id=:d AND generation=:g",d=deployment_id,g=generation)
            model=binding.get('model_connection_id',current[0][0] if current else None)
            memory=binding.get('memory_instance_id',current[0][1] if current else None)
            try:
                self.product._validate_release_dependencies(con,owner,target[0][0])
                self.product._require_model_connection(con,owner,model)
                self.product._require_memory_instance(con,owner,memory)
                if not self.product.check_quota(owner,'versions_per_agent',increment=0,connection=con,agent_id=agent_id):
                    raise ProductError('version quota exceeded')
                checks.append({'code':'DEPENDENCIES_AUTH_QUOTA','state':'PASSED','message':'引用、授权与版本额度通过'})
            except ProductError as exc:
                checks.append({'code':'DEPENDENCIES_AUTH_QUOTA','state':'BLOCKED','message':str(exc)})
        before=self.product.get_version(owner,deployment['active_version_id'])
        after=self.product.get_version(owner,target[0][0])
        def snapshot(v,mc,mi):
            return {'version_id':v['id'],'runtime_kind':v['runtime_kind'],'mode':v['mode'],
                    'instructions_sha256':hashlib.sha256(v['system_prompt'].encode()).hexdigest(),
                    'source_sha256':v.get('source_sha256'),'image_digest':v.get('image_digest'),
                    'capabilities':v.get('capabilities') or {},'model_connection_id':mc,'memory_instance_id':mi}
        old=snapshot(before,current[0][0] if current else None,current[0][1] if current else None)
        new=snapshot(after,model,memory)
        return {'allowed':not any(c['state']=='BLOCKED' for c in checks),'checks':checks,
                'generation':generation,'diff':[{'field':k,'before':old[k],'after':new[k]} for k in old if old[k]!=new[k]]}

    def promote(self, owner, deployment_id, expected_revision, expected_generation):
        # Owner lock also serializes candidate edits; the final generation check is in release.
        with self.ledger._tx() as con:
            lock_owner(con,owner)
            self._service(con,owner,deployment_id)
            rows=con.run('SELECT source_version_id,revision FROM service_candidates WHERE deployment_id=:d AND owner_id=:o FOR UPDATE',d=deployment_id,o=owner)
            if not rows or rows[0][1] != expected_revision:
                raise ProductError('candidate changed; refresh before releasing')
            version_id=rows[0][0]
        version=self.product.get_version(owner,version_id)
        publication=self.product.publish(owner,version['agent_id'],version_id)
        return self.product.release(owner,deployment_id,publication['id'],actor_id=owner,
            reason='发布候选版本',expected_generation=expected_generation,_candidate_revision=expected_revision)

    def evidence(self, owner, turn_id):
        turn=self.product.get_turn(turn_id)
        if not turn or turn['owner_id'] != owner:
            raise ProductError('turn not found')
        session=self.product.get_session(owner,turn['session_id'])
        execution=self.product.execution_by_job(turn['job_id']) if turn.get('job_id') else None
        trace=self.product.turn_steps(owner,turn_id) or {'steps':[],'tools':[]}
        with self.ledger._tx() as con:
            rows=con.run("SELECT service_revision_id FROM agent_sessions WHERE id=:s AND owner_id=:o",s=session['id'],o=owner)
            revision_id=rows[0][0] if rows else None
            artifacts=con.run("SELECT name,sha256,bytes,version FROM session_files WHERE session_id=:s AND artifact=TRUE AND deleted=FALSE",s=session['id'])
            remote=con.run('SELECT tool,state,error FROM external_mcp_calls WHERE turn_id=:t AND owner_id=:o ORDER BY created_at',t=turn_id,o=owner)
        tools=list(trace.get('tools') or [])+[{'tool':r[0],'status':r[1],'error':r[2]} for r in remote]
        job=self.ledger.get(turn['job_id']) if turn.get('job_id') else None
        return {'turn_id':turn_id,'session_id':session['id'],'deployment_id':session['deployment_id'],
                'service_revision_id':revision_id,'version_id':session['version_id'],'execution':execution,
                'state':turn['state'],'request_summary':str(turn.get('input') or '')[:300],
                'result_summary':str(turn.get('assistant_message') or '')[:500],
                'failure':failure_explanation(turn['state'],turn.get('error'),tools),
                'steps':trace.get('steps') or [],'tools':tools,
                'artifact_scope':'session_current','artifacts':[dict(name=r[0],sha256=r[1],bytes=r[2],version=r[3]) for r in artifacts],
                'resource':{k:(job or {}).get(k) for k in ('state','runtime_kind','release_state')},
                'error':turn.get('error')}
