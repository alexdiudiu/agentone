"""Real VM BYO -> shared mailbox -> one-shot code child -> Memory/Workspace."""
import argparse
import base64
import json
import os
import secrets
from pathlib import Path

from provider.adapter import DockerAdapter
from provider.agent_domain import AgentDomain
from provider.code_adapter import CodeAdapter,PROFILE
from provider.conversations import Conversations
from provider.db import Store
from provider.drafts import Drafts
from provider.harness_contract import CAPABILITIES,catalog
from provider.health_monitor import HealthMonitor
from provider.infra_configuration import catalog as infrastructure_catalog
from provider.infra_control import InfraControl
from provider.managed_contract import IMPLEMENTATIONS
from provider.vm import VMAdapter
from provider.worker import Worker

SOURCE=b'''import json,pathlib,runpy,sys
context=json.load(sys.stdin)
assert context['capabilities']['code_execution']['operations']==['execute']
call=runpy.run_path('/workspace/capability_client.py')['call']
assert call('code.acquire')['ok']
mode=context['input']['text']
source='import time;time.sleep(60)' if mode=='timeout' else 'print(sum([6,12,24]))'
response=call('code.execute',source)
assert response['ok']
result=response['result']
if mode=='timeout':
 assert result['status']=='timeout'
 files=[]
else:
 assert result['status']=='completed' and result['exit_code']==0 and result['text'].strip()=='42'
 assert call('put','code_total',{'total':42})['ok']
 pathlib.Path('code-proof.json').write_text(json.dumps({'total':int(result['text']),'source':'independent code environment'}))
 files=['code-proof.json']
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'Code validation complete','result':{'code_status':result['status']},'workspace_commit':{'files':files}}))
'''


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--recover',action='store_true');args=parser.parse_args()
    root=Path(os.environ['PROVIDER_DATA']);store=Store(root);store.init()
    code=CodeAdapter(root);adapters={'container':DockerAdapter(),'vm':VMAdapter()}
    worker=Worker(store,adapters,capability_adapters={('container','code'):code},managed_adapters={('code-managed-v1','container'):code})
    def counts():return {'unreleased_main':len(store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")),
                         'unreleased_children':len(store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")),
                         'managed_instances':sum(len(a.list_managed()) for a in adapters.values())}
    if args.recover:
        before=counts();worker.recover();value=counts();assert not any(value.values()),str(value)
        recovered=store.query("SELECT state,error FROM infra_executions WHERE error='WORKER_RESTARTED'")
        (root/'code-agent-recovery.json').write_text(json.dumps({'passed':True,'before':before,'recovered_executions':len(recovered),**value}));return
    import provider.infra_configuration as configuration
    original=infrastructure_catalog();configuration.catalog=lambda:original|{'profiles':original['profiles']+[{'name':'code-candidate','version':'1',**PROFILE}]}
    CAPABILITIES['code_execution']=CAPABILITIES['code_execution']|{'state':'implemented'}
    IMPLEMENTATIONS['code-managed-v1']={'purpose':'code','operations':['execute'],'adapter_sha256':code.implementation_sha256,'profile_ref':PROFILE['profile_ref']}
    owner='v33c2-'+secrets.token_hex(4)
    store.seed_users({owner:{'role':'user','token':secrets.token_urlsafe(32),'grants':['register','publish','invoke','workspace_write','platform:manage','capability:code']}})
    infra=InfraControl(store)
    provider=infra.create_provider(owner,{'name':'Code chain candidate','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['vm','container']},'provider')
    infra.provider_action(owner,provider['id'],{'action':'verify','expected_revision':0},'verify')
    main=None
    for index in [0,2]:
        template=infra.create_template(owner,provider['id'],original['profiles'][index],'main-'+str(index))
        infra.template_action(owner,template['id'],{'action':'verify','expected_revision':0},'verify-'+str(index));main=template
    template=infra.create_template(owner,provider['id'],{'name':'code-candidate','version':'1',**PROFILE},'code')
    infra.template_action(owner,template['id'],{'action':'verify','expected_revision':0},'verify-code')
    infra.provider_action(owner,provider['id'],{'action':'enable','expected_revision':1},'enable')
    c=catalog();operations={'workspace':['write_file'],'memory':['get','put'],'code_execution':['execute']}
    declaration={'harness_id':'byo-python-v2','protocol':'agentone-conversation-v2','dependency_profile':'stdlib-v1','catalog_sha256':c['catalog_sha256'],
                 'capabilities':[{'capability_id':k,'implementation_id':c['capabilities'][k]['implementation_id'],'operations':ops} for k,ops in operations.items()]}
    body={'name':'Code VM chain','mode':'byo','source_b64':base64.b64encode(SOURCE).decode(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'',
          'policy':{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':[],'model':False},
          'harness':{'template_id':main['id'],'declaration':declaration,'managed_templates':{'code_execution':template['id']}}}
    drafts=Drafts(store);domain=Conversations(store)
    draft=drafts.create(owner,body,'draft');pub=drafts.release(owner,draft['id'],0,'publish','release')['publication']
    report={'scope':'real VM BYO -> SDK/mailbox -> managed code allocation/tool -> Memory/Workspace; no model or MCP','cases':{}}
    monitor=HealthMonitor(store);monitor.start()
    try:
        original_execute=code.execute
        for mode in ['normal','timeout','cancel']:
            conv=domain.create(owner,pub['id'],mode)
            turn=domain.submit(owner,conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':mode}},mode)
            execution,lease=store.admit();assert execution['id']==turn['execution_id']
            if mode=='cancel':
                def cancel(row,source,*,check):
                    checks=0
                    def canceled_check():
                        nonlocal checks
                        checks+=1
                        if checks==2:store.cancel(execution['id'])
                        check()
                    return original_execute(row,source,check=canceled_check)
                code.execute=cancel
            worker.run_one(execution,lease)
            code.execute=original_execute
            state=store.query('SELECT state,error FROM infra_executions WHERE id=?',(execution['id'],))[0]
            assert state['state']==('CANCELED' if mode=='cancel' else 'SUCCEEDED'),str(state)
            calls=store.query('SELECT seq,op,status FROM managed_tool_calls WHERE execution_id=?',(execution['id'],))
            resources=store.query('SELECT runtime_kind,purpose,state FROM capability_resource_leases WHERE execution_id=?',(execution['id'],))
            assert resources==[{'runtime_kind':'container','purpose':'code','state':'RELEASED'}],str(resources)
            files=AgentDomain(store).get_workspace(owner,conv['workspace_id'])['files']
            if mode=='normal':
                value=json.loads(base64.b64decode(files['code-proof.json']));assert value['total']==42
                assert store.query('SELECT seq FROM capability_calls WHERE execution_id=?',(execution['id'],))==[{'seq':3}]
                receipt=json.loads(store.query('SELECT response_json FROM managed_tool_calls WHERE execution_id=?',(execution['id'],))[0]['response_json'])
                assert receipt['result']['text'].strip()=='42'
            else:
                assert not files
                assert not store.query('SELECT seq FROM capability_calls WHERE execution_id=?',(execution['id'],))
            if mode=='timeout':
                receipt=json.loads(store.query('SELECT response_json FROM managed_tool_calls WHERE execution_id=?',(execution['id'],))[0]['response_json'])
                assert receipt['result']['status']=='timeout'
            if mode=='cancel':assert not store.query('SELECT execution_id FROM conversation_results WHERE execution_id=?',(execution['id'],))
            assert calls==[{'seq':2,'op':'code.execute','status':'UNKNOWN' if mode=='cancel' else 'OK'}],str(calls)
            value=counts();assert not any(value.values()),str(value)
            report['cases'][mode]={'state':state['state'],'tool_calls':calls,'resources':resources,'workspace_artifact_verified':mode=='normal','no_workspace_commit':mode!='normal',**value}
        report.update(passed=True,model_calls=0,publication_budget=json.loads(store.query('SELECT binding_json FROM publication_harness')[0]['binding_json'])['managed']['budget'])
        # A durable running execution holds a real idle code child when this process exits.
        # Its parent lease reserves VM budget; no fourth VM instance is booted for this recovery seed.
        conv=domain.create(owner,pub['id'],'recovery-seed')
        turn=domain.submit(owner,conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'recovery'}},'recovery-seed')
        execution,lease=store.admit();assert execution['id']==turn['execution_id']
        store.set_lease(lease['id'],'READY');store.transition(execution['id'],'RUNNING')
        from provider.managed_resources import ManagedResources
        allocated=ManagedResources(store,{('code-managed-v1','container'):code}).acquire(execution['id'],lease['id'],{'seq':1,'capability_id':'code_execution'})
        assert allocated['ok']
        report['recovery_seed']={'real_code_child_ready':True,'parent_vm_instance_created':False,'counts':counts()}
        (root/'code-agent-result.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:monitor.stop()


if __name__=='__main__':main()
