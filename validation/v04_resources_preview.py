"""Disposable UI data only; synthetic leases are not evidence of actual sandbox runs."""
import json,os,time
os.environ.setdefault('AGENTONE_PREVIEW_PORT','18236')
for key in ('HARNESS','BROWSER','CAPABILITIES','FULL','MEMORY'):
    os.environ['AGENTONE_PREVIEW_'+key]='1'
from validation import v04_deployments_preview as prior
base=prior.base
from provider.memory_forget import ForgetLedger
from provider.harness_contract import CAPABILITIES
from provider.skills import Skills
from provider.knowledge import Knowledge
from provider.deployments import Deployments
from provider.lifecycle import Lifecycle
from provider import business_backend
ledger=ForgetLedger.initialize(base.root/'knowledge-ledger');os.environ['PROVIDER_KNOWLEDGE_LEDGER']=str(ledger.path)
for kind in ('knowledge','mcp_business'):CAPABILITIES[kind]=CAPABILITIES[kind]|{'state':'implemented'}
business_backend.BACKEND=business_backend.BusinessBackend({'policy_id':'PUBLIC-UI-FIXTURE','version':'1','limits_cents':{'hotel':50000,'meal':10000,'taxi':20000}})
for record in base.records.values():record['grants'].extend(['capability:knowledge','capability:business_mcp'])
base.api.store.seed_users(base.records)
skill=Skills(base.api.store);d=skill.create('developer',{'name':'expense-review','description':'按制度核对报销并列明出处。','instructions':'先读取政策出处，再核对金额；指出超限，不代替审批。'},'fixture-skill');skill.publish('developer',d['id'],0,'fixture-skill-version')
Knowledge(base.api.store).create('developer',{'title':'公开测试报销制度','text':'这是UI测试夹具，不是企业真实制度。\n\n酒店住宿每晚上限500元，餐费每天100元。\n\n每次核对均需记录政策版本和原文出处。'},'fixture-knowledge')
deploy=Deployments(base.api.store);life=Lifecycle(base.api.store)
pubs=prior.domain.publications('developer');service=deploy.create('developer','研究报告服务 · UI夹具',pubs[-1]['id'],'fixture-service')
for i in range(22):
    cid=deploy.create_conversation('developer',service['id'],'fixture-history-'+str(i))['conversation_id']
    life.close('developer',cid,0,'fixture-close-'+str(i));life.cleanup('developer',cid,'fixture-cleanup-'+str(i))
cid=deploy.create_conversation('developer',service['id'],'fixture-failed')['conversation_id']
turn=deploy.submit('developer',service['id'],cid,{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'运行关系UI测试夹具'}},'fixture-turn')
execution,lease=base.api.store.admit()
base.api.store.set_lease(lease['id'],'READY');base.api.store.transition(execution['id'],'RUNNING')
with base.api.store.tx() as con:
    child=con.execute("SELECT id,provider_id FROM infra_template_versions WHERE purpose='browser' LIMIT 1").fetchone()
    con.execute('INSERT INTO execution_resource_budgets VALUES(?,?,?,?,?)',(execution['id'],lease['id'],4,3072,2))
    now=time.time()
    con.execute("INSERT INTO capability_resource_leases(id,execution_id,request_key,request_hash,provider_id,template_id,runtime_kind,purpose,instance_name,backend_instance_id,cpu,memory_mb,expires_at,state,created_at,updated_at) VALUES(?,?,?,?,?,?,'container','browser',?,NULL,1,512,?,'UNKNOWN',?,?)",
                ('ui-child',execution['id'],'ui','e'*64,child['provider_id'],child['id'],'ui-fixture-only',now+600,now,now))
    con.execute("UPDATE infra_executions SET state='FAILED',error='WORKER_RESTARTED' WHERE id=?",(execution['id'],))
base.api.store.set_lease(lease['id'],'RELEASED')
deploy.switch('developer',service['id'],0,pubs[0]['id'],'fixture-switch')
queued=deploy.create_conversation('developer',service['id'],'fixture-queued')['conversation_id']
deploy.submit('developer',service['id'],queued,{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'排队UI夹具'}},'fixture-queued-turn')
if __name__=='__main__':
    print(json.dumps({'fixture_root':str(base.root),'service_id':service['id'],'failed_conversation':cid,'queued_conversation':queued,'scope':'UI fixtures only; no sandboxes or model requests'}),flush=True)
    try:base.uvicorn.run(base.app,host='127.0.0.1',port=base.port,log_level='warning',access_log=False)
    finally:
        if base.fixture_monitor:base.fixture_monitor.stop()
