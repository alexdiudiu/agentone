"""Real VM Harness paths: native BYO, no Workspace access, bounded standard Loop."""
import base64
import argparse
import json
import os
from pathlib import Path
import secrets
import time

from provider.adapter import DockerAdapter
from provider.agent_domain import AgentDomain
from provider.conversations import Conversations
from provider.cube import CubeAdapter
from provider.db import Store
from provider.drafts import Drafts
from provider.harness_contract import catalog
from provider.health_monitor import HealthMonitor
from provider.infra_configuration import catalog as infrastructure_catalog
from provider.infra_control import InfraControl
from provider.vm import VMAdapter
from provider.worker import Worker

BYO_SOURCE = b'''import csv,json,pathlib,runpy,sys
c=json.load(sys.stdin)
call=runpy.run_path('/workspace/capability_client.py')['call']
assert 'write_file' in c['harness']['workspace_operations']
amount=int(list(csv.DictReader(pathlib.Path('data.csv').read_text().splitlines()))[0]['amount'])
assert call('put','amount',{'amount':amount})['ok']
memory=call('get','amount');assert memory['ok'] and memory['value']['amount']==amount
info=call('mcp.call','runtime_info',{'kind':'vm'});assert info['ok']
pathlib.Path('proof.txt').write_text('harness amount='+str(amount))
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'Native Harness task completed','result':{'native_capabilities_ok':True,'amount':amount,'binding_sha256':c['harness']['binding_sha256']},'checkpoint':{'amount':amount},'workspace_commit':{'files':['proof.txt']}}))
'''
NO_FILES_SOURCE = b'''import json,pathlib,sys
c=json.load(sys.stdin)
assert c['harness']['workspace_operations']==[] and c['attachments']==[]
assert not pathlib.Path('data.csv').exists()
pathlib.Path('scratch.txt').write_text('guest temporary file remains allowed')
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'No platform file import or persistence','result':{'no_import':True,'temporary_file_allowed':pathlib.Path('scratch.txt').exists()}}))
'''


def main():
    parser=argparse.ArgumentParser();mode=parser.add_mutually_exclusive_group();mode.add_argument('--native-only',action='store_true');mode.add_argument('--model-only',action='store_true');args=parser.parse_args()
    root=Path(os.environ['PROVIDER_DATA']);store=Store(root);store.init()
    owner='v32-check-'+secrets.token_hex(5)
    store.seed_users({owner:{'role':'user','token':secrets.token_urlsafe(32),'grants':['register','publish','invoke','workspace_write','model:deepseek-anthropic-v1','platform:manage']}})
    infra=InfraControl(store);provider=infra.create_provider(owner,{'name':'Harness main VM','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['vm']},'provider')
    infra.provider_action(owner,provider['id'],{'action':'verify','expected_revision':0},'verify')
    template=infra.create_template(owner,provider['id'],infrastructure_catalog()['profiles'][2],'template')
    infra.template_action(owner,template['id'],{'action':'verify','expected_revision':0},'verify-template')
    infra.provider_action(owner,provider['id'],{'action':'enable','expected_revision':1},'enable')
    adapters={'container':DockerAdapter(),'microvm':CubeAdapter(root),'vm':VMAdapter()}
    worker=Worker(store,adapters);domain=Conversations(store);drafts=Drafts(store)
    monitor=HealthMonitor(store);monitor.start()

    def body(name,source,operations,standard=False):
        c=catalog();capabilities=[{'capability_id':kind,'implementation_id':c['capabilities'][kind]['implementation_id'],'operations':ops} for kind,ops in operations.items() if ops]
        declaration={'harness_id':'standard-loop-v1' if standard else 'byo-python-v2','protocol':'agentone-conversation-v2','dependency_profile':'stdlib-v1','catalog_sha256':c['catalog_sha256'],'capabilities':capabilities}
        return {'name':name,'mode':'configured' if standard else 'byo','source_b64':'' if standard else base64.b64encode(source).decode(),
            'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external',
            'system':'Reply briefly with HARNESS_OK. No tool use is necessary.' if standard else '',
            'policy':{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':operations.get('memory',[]),'mcp_tools':operations.get('mcp',[]),'model':bool(operations.get('model'))},
            'harness':{'template_id':template['id'],'declaration':declaration}}

    def execute(publication,key):
        conv=domain.create(owner,publication['id'],'conversation-'+key)
        AgentDomain(store).update_workspace(owner,conv['workspace_id'],0,{'data.csv':base64.b64encode(b'amount\n42\n').decode()})
        turn=domain.submit(owner,conv['id'],{'expected_version':0,'expected_workspace_revision':1,'input':{'text':'Validate this Harness with the provided small CSV.'}},'turn-'+key)
        execution,lease=store.admit();assert execution['id']==turn['execution_id']
        request=json.loads(execution['request_json']);assert request['_agent']['harness_sha256']==publication['harness']['binding_sha256']
        worker.run_one(execution,lease)
        state=store.query('SELECT state,error FROM infra_executions WHERE id=?',(execution['id'],))[0]
        assert state['state']=='SUCCEEDED',key+' failed: '+str(state['error'])
        assert not store.query("SELECT * FROM runtime_leases WHERE execution_id=? AND state!='RELEASED'",(execution['id'],))
        output=json.loads(store.query('SELECT output_json FROM conversation_results WHERE execution_id=?',(execution['id'],))[0]['output_json'])
        return conv,execution,output

    def standard_turn():
        standard=body('Standard real-model Harness',b'',{'workspace':['read_file'],'model':['call']},standard=True)
        standard_draft=drafts.create(owner,standard,'standard-draft')
        third=drafts.release(owner,standard_draft['id'],0,'publish','standard-release')['publication']
        standard_conv,standard_execution,standard_output=execute(third,'standard')
        models=store.query("SELECT status,response_json FROM external_calls WHERE execution_id=? AND kind='model'",(standard_execution['id'],))
        assert 1<=len(models)<=6 and all(r['status']=='OK' for r in models)
        assert all(json.loads(r['response_json']).get('real_model_call') is True for r in models)
        audits=[json.loads(r['detail']) for r in store.query("SELECT detail FROM events WHERE execution_id=? AND kind='CAPABILITY_CALL'",(standard_execution['id'],))]
        model_audits=[r for r in audits if r.get('capability')=='model']
        assert model_audits and all(r.get('declared_tools')==['read_file'] and r.get('harness_sha256')==third['harness']['binding_sha256'] for r in model_audits)
        assert not store.query("SELECT * FROM runtime_leases WHERE state!='RELEASED'")
        assert all(not adapter.list_managed() for adapter in adapters.values())
        return {'state':'SUCCEEDED','loop_owner':third['harness']['loop_owner'],'real_model_calls':len(models),'declared_tools':['read_file'],'fixed_harness_audit':True,'lease_released':True}

    try:
        if args.model_only:
            standard_result=standard_turn()
            report={'passed':True,'validation_scope':'standard_live_model_only','standard':standard_result,'total_executions':1,'models_called':standard_result['real_model_calls'],'unreleased_leases':0,'managed_instances':0}
            (root/'harness-result.json').write_text(json.dumps(report,indent=2)+'\n')
            return
        byo=body('BYO native Harness',BYO_SOURCE,{'workspace':['read_file','write_file'],'memory':['get','put'],'mcp':['runtime_info']})
        draft=drafts.create(owner,byo,'byo-draft')
        first=drafts.release(owner,draft['id'],0,'publish','byo-release')['publication']
        conv,execution,output=execute(first,'byo')
        assert output['result']['native_capabilities_ok'] and output['result']['amount']==42
        assert output['result']['binding_sha256']==first['harness']['binding_sha256']
        workspace=AgentDomain(store).get_workspace(owner,conv['workspace_id'])
        assert 'proof.txt' in workspace['files']
        calls=store.query('SELECT op,status FROM capability_calls WHERE execution_id=? ORDER BY seq',(execution['id'],))
        assert [(r['op'],r['status']) for r in calls]==[('put','OK'),('get','OK')]
        assert store.query("SELECT status FROM external_calls WHERE execution_id=? AND kind='mcp'",(execution['id'],))[0]['status']=='OK'
        native_result={'state':'SUCCEEDED','loop_owner':first['harness']['loop_owner'],'native_memory_mcp_and_file':True,'lease_released':True}

        updated=body('BYO no platform files',NO_FILES_SOURCE,{})
        drafts.update(owner,draft['id'],0,updated,'byo-update')
        second=drafts.release(owner,draft['id'],1,'publish','byo-republish')['publication']
        no_files_conv,no_files_execution,no_files_output=execute(second,'no-files')
        assert no_files_output['result']['no_import'] and no_files_output['result']['temporary_file_allowed']
        saved=AgentDomain(store).get_workspace(owner,no_files_conv['workspace_id'])
        assert set(saved['files'])=={'data.csv'}
        assert domain.get(owner,conv['id'])['publication']['harness']['binding_sha256']==first['harness']['binding_sha256']

        if args.native_only:
            assert not store.query("SELECT * FROM external_calls WHERE kind='model'")
            assert not store.query("SELECT * FROM runtime_leases WHERE state!='RELEASED'")
            assert all(not adapter.list_managed() for adapter in adapters.values())
            report={'passed':True,'validation_scope':'byo_native_no_model','byo_native':native_result,
                'no_workspace':{'state':'SUCCEEDED','no_file_import':True,'no_scratch_persistence':True,'guest_temporary_fs_allowed':True},
                'old_publication_binding_unchanged':True,'standard':{'state':'NOT_RUN','reason':'requires explicit real-model authorization'},
                'total_executions':2,'models_called':0,'unreleased_leases':0,'managed_instances':0}
            (root/'harness-result.json').write_text(json.dumps(report,indent=2)+'\n')
            return

        standard_result=standard_turn()
        report={'passed':True,'validation_scope':'byo_and_standard_live_model','byo_native':native_result,'no_workspace':{'state':'SUCCEEDED','no_file_import':True,'no_scratch_persistence':True,'guest_temporary_fs_allowed':True},
            'old_publication_binding_unchanged':True,'standard':standard_result,
            'total_executions':3,'models_called':standard_result['real_model_calls'],'unreleased_leases':0,'managed_instances':0}
        (root/'harness-result.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:
        monitor.stop()


if __name__=='__main__':main()
