"""Real VM SDK -> host scoped long-term KV, cross-conversation and fault evidence."""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets

from provider.adapter import DockerAdapter
from provider.agent_domain import AgentDomain
from provider.conversations import Conversations
from provider.db import Store
from provider.drafts import Drafts
from provider.harness_contract import CAPABILITIES,catalog
from provider.health_monitor import HealthMonitor
from provider.infra_configuration import catalog as infrastructure_catalog
from provider.infra_control import InfraControl
from provider.lifecycle import Lifecycle
from provider.long_memory import LongMemory
from provider.long_memory_calls import LongMemoryCalls
from provider.products import Denied
from provider.vm import VMAdapter
from provider.worker import Worker

VALUE={'total':42,'label':'public-memory-proof'}
SOURCE=b'''import json,pathlib,runpy,sys,time
context=json.load(sys.stdin);call=runpy.run_path('/workspace/capability_client.py')['call']
mode=context['input']['text'];files=[]
assert context['capabilities']['memory_longterm']['operations']==['delete','get','put']
if mode=='write':
 assert call('long_memory.get','fact')['record']['found'] is False
 assert call('long_memory.put','fact',{'total':42,'label':'public-memory-proof'},expected_revision=0)['ok']
 assert call('put','session_fact',{'session':True})['ok']
 proof={'total':42,'written':True};name='write-proof.json'
elif mode=='read':
 record=call('long_memory.get','fact')['record'];assert record['found'] and record['value']['total']==42
 assert record['writer_kind']=='execution' and record['source_execution_id'] and record['source_conversation_id']
 assert call('get','session_fact')['found'] is False
 proof={'total':record['value']['total'],'revision':record['revision'],'session_isolated':True};name='read-proof.json'
elif mode in ('fail','cancel'):
 pathlib.Path('must-not-commit.json').write_text('{"uncommitted":true}')
 key='failure_fact' if mode=='fail' else 'cancel_fact'
 assert call('long_memory.put',key,{'confirmed':True},expected_revision=0)['ok']
 if mode=='fail':raise SystemExit(7)
 time.sleep(60)
 assert call('long_memory.put','must_not_write',True,expected_revision=0)['ok']
 raise RuntimeError('Canceled execution continued')
elif mode=='revoke':
 call('long_memory.get','fact')
 raise RuntimeError('Revoked read returned to guest')
else:
 records={key:call('long_memory.get',key)['record'] for key in ['fact','failure_fact','cancel_fact']}
 assert all(r['found'] and r['revision']==1 for r in records.values())
 assert records['fact']['value']['total']==42
 assert records['failure_fact']['value']==records['cancel_fact']['value']=={'confirmed':True}
 proof={'total':42,'failed_write_persisted':True,'canceled_write_persisted':True};name='final-proof.json'
pathlib.Path(name).write_text(json.dumps(proof));files=[name]
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'Public Memory validation complete','result':{'mode':mode},'workspace_commit':{'files':files}}))
'''


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--recover',action='store_true');args=parser.parse_args()
    root=Path(os.environ['PROVIDER_DATA']);store=Store(root);store.init()
    adapters={'container':DockerAdapter(),'vm':VMAdapter()};worker=Worker(store,adapters)
    def counts():
        return {'unreleased_main':len(store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")),
                'unreleased_children':len(store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")),
                'managed_instances':sum(len(a.list_managed()) for a in adapters.values())}
    if args.recover:
        worker.recover();value=counts()
        if any(value.values()):raise RuntimeError('Long-term Memory candidate resources remain')
        (root/'long-memory-recovery.json').write_text(json.dumps({'passed':True,**value}));return
    if Path('/run/secrets/model.json').exists():raise RuntimeError('No model configuration may be mounted')
    from provider.memory_forget import ForgetLedger
    from provider.runtime_configuration import configure
    ledger=ForgetLedger.initialize(root/'independent-journal');os.environ['PROVIDER_MEMORY_LEDGER']=str(ledger.path)
    config=root/'runtime.json';config.write_text(json.dumps({'version':1,'enabled':['memory_longterm']}));os.environ['PROVIDER_RUNTIME_CONFIGURATION']=str(config)
    configure(store)
    owner='v34a3-'+secrets.token_hex(4);token=secrets.token_urlsafe(32)
    grants=['register','publish','invoke','workspace_write','platform:manage','memory:read','memory:write']
    store.seed_users({owner:{'role':'user','token':token,'grants':grants}})
    infra=InfraControl(store)
    provider=infra.create_provider(owner,{'name':'Long-term Memory VM candidate','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['vm']},'provider')
    infra.provider_action(owner,provider['id'],{'action':'verify','expected_revision':0},'verify')
    template=infra.create_template(owner,provider['id'],infrastructure_catalog()['profiles'][2],'main')
    infra.template_action(owner,template['id'],{'action':'verify','expected_revision':0},'verify-main')
    infra.provider_action(owner,provider['id'],{'action':'enable','expected_revision':1},'enable')
    c=catalog();ops={'workspace':['write_file'],'memory':['get','put'],'memory_longterm':['get','put','delete']}
    declaration={'harness_id':'byo-python-v2','protocol':'agentone-conversation-v2','dependency_profile':'stdlib-v1','catalog_sha256':c['catalog_sha256'],
                 'capabilities':[{'capability_id':k,'implementation_id':c['capabilities'][k]['implementation_id'],'operations':v} for k,v in ops.items()]}
    body={'name':'Long-term Memory real VM','mode':'byo','source_b64':base64.b64encode(SOURCE).decode(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'',
          'policy':{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':[],'model':False},'harness':{'template_id':template['id'],'declaration':declaration}}
    drafts=Drafts(store);domain=Conversations(store);memory=LongMemory(store)
    draft=drafts.create(owner,body,'draft');product=drafts.prepare(owner,draft['id'],0,'prepare')
    namespace=memory.create(owner,product['id'],'explicit-namespace')
    pub=drafts.release(owner,draft['id'],0,'publish','release')['publication']
    report={'scope':'six real VM SDK/mailbox runs with host long-term KV; fixed public inputs; no models','cases':{}}
    monitor=HealthMonitor(store);original_call=LongMemoryCalls.call;conversations={};executions={}
    try:
        monitor.start()
        for mode in ('write','read','fail','cancel','revoke','verify'):
            conv=conversations['read'] if mode=='verify' else domain.create(owner,pub['id'],mode)
            conversations[mode]=conv
            current=domain.get(owner,conv['id']);workspace=AgentDomain(store).get_workspace(owner,conv['workspace_id'])
            turn=domain.submit(owner,conv['id'],{'expected_version':current['version'],'expected_workspace_revision':workspace['revision'],'input':{'text':mode}},mode)
            execution,lease=store.admit();executions[mode]=execution['id']
            if execution['id']!=turn['execution_id']:raise RuntimeError('Unexpected candidate execution')
            checks={'revoked_replay_denied':False,'canceled_after_committed_write':False}
            def dispatch(self,eid,lid,request):
                response=original_call(self,eid,lid,request)
                if mode=='cancel' and request['op']=='long_memory.put' and response.get('ok'):
                    store.cancel(eid);checks['canceled_after_committed_write']=True
                if mode=='revoke':
                    with store.tx() as con:con.execute('DELETE FROM owner_grants WHERE owner=? AND permission=?',(owner,'memory:read'))
                    try:original_call(self,eid,lid,request)
                    except Denied:checks['revoked_replay_denied']=True
                    else:raise AssertionError('Revoked replay returned a cached record')
                    raise Denied('Candidate grant revoked before mailbox response')
                return response
            LongMemoryCalls.call=dispatch
            try:worker.run_one(execution,lease)
            finally:LongMemoryCalls.call=original_call
            state=store.query('SELECT state,error FROM infra_executions WHERE id=?',(execution['id'],))[0]
            expected='FAILED' if mode in ('fail','revoke') else 'CANCELED' if mode=='cancel' else 'SUCCEEDED'
            if state['state']!=expected:raise RuntimeError('Unexpected Memory candidate execution state')
            files=AgentDomain(store).get_workspace(owner,conv['workspace_id'])['files']
            if mode in ('write','read','verify'):
                name={'write':'write-proof.json','read':'read-proof.json','verify':'final-proof.json'}[mode]
                proof=json.loads(base64.b64decode(files[name]))
                if proof.get('total')!=42:raise ValueError('VM Workspace proof mismatch')
                if mode=='read' and proof!={'total':42,'revision':1,'session_isolated':True}:raise ValueError('Cross-conversation proof mismatch')
                if mode=='verify' and proof!={'total':42,'failed_write_persisted':True,'canceled_write_persisted':True}:raise ValueError('Failed/canceled write proof mismatch')
            else:
                if files or store.query('SELECT execution_id FROM conversation_results WHERE execution_id=?',(execution['id'],)):raise ValueError('Failed/canceled task committed output')
            if mode=='write':
                record=memory.get(owner,product['id'],'fact')
                if record['value']!=VALUE or record['source_execution_id']!=execution['id'] or record['source_conversation_id']!=conv['id'] or record['writer_kind']!='execution':raise ValueError('Host-derived provenance mismatch')
            if mode=='cancel' and not checks['canceled_after_committed_write']:raise ValueError('Cancellation injection missed')
            if mode=='revoke':
                if not checks['revoked_replay_denied']:raise ValueError('Revoked replay not checked')
                store.seed_users({owner:{'role':'user','token':token,'grants':grants}})
            value=counts()
            if any(value.values()):raise RuntimeError('VM candidate resources remain')
            calls=store.query('SELECT seq,kind,status FROM external_calls WHERE execution_id=? ORDER BY seq',(execution['id'],))
            report['cases'][mode]={'state':state['state'],'calls':calls,'workspace_proof_verified':mode in ('write','read','verify'),'no_success_commit':mode in ('fail','cancel','revoke'),**checks,**value}
        for key,mode in [('failure_fact','fail'),('cancel_fact','cancel')]:
            record=memory.get(owner,product['id'],key)
            if record['value']!={'confirmed':True} or record['source_execution_id']!=executions[mode] or record['source_conversation_id']!=conversations[mode]['id']:raise ValueError('Fault write provenance mismatch')
        if memory.get(owner,product['id'],'must_not_write')['found']:raise ValueError('Post-cancel write occurred')
        lifecycle=Lifecycle(store);old=conversations['write'];version=domain.get(owner,old['id'])['version']
        lifecycle.close(owner,old['id'],version,'close-original');job=lifecycle.cleanup(owner,old['id'],'cleanup-original')
        if job['state']!='DONE' or memory.get(owner,product['id'],'fact')['value']!=VALUE:raise ValueError('Conversation cleanup removed long-term Memory')
        if conversations['write']['memory_id']==conversations['read']['memory_id']:raise ValueError('Session Memory accidentally shared')
        for table,column in [('external_calls','response_json'),('long_memory_receipts','response_json')]:
            content=json.dumps(store.query('SELECT '+column+' FROM '+table))
            if 'public-memory-proof' in content:raise ValueError('Private value cached in receipt')
        if store.query("SELECT seq FROM external_calls WHERE kind='model'"):raise ValueError('Unexpected model call')
        report.update(passed=True,actual_vm_executions=6,model_calls=0,no_model_configuration_mounted=True,same_agent_cross_conversation_verified=True,
                      failed_and_canceled_confirmed_writes_preserved=True,host_provenance_verified=True,session_memory_isolated=True,
                      original_conversation_cleanup_preserved_longterm=True,no_plaintext_value_in_host_receipts=True,schema=17)
        (root/'long-memory-result.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:LongMemoryCalls.call=original_call;monitor.stop()


if __name__=='__main__':main()
