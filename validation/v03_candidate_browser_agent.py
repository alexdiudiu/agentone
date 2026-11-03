"""Isolated real VM Agent -> mailbox -> real offline Browser -> Workspace."""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets

from provider.adapter import DockerAdapter
from provider.agent_domain import AgentDomain
from provider.browser_adapter import BrowserAdapter, PROFILE
from provider.conversations import Conversations
from provider.cube import CubeAdapter
from provider.db import Store
from provider.drafts import Drafts
from provider.harness_contract import CAPABILITIES, HARNESS, catalog
from provider.health_monitor import HealthMonitor
from provider.infra_configuration import catalog as infrastructure_catalog
from provider.infra_control import InfraControl
from provider.managed_contract import IMPLEMENTATIONS
from provider.vm import VMAdapter
from provider.worker import Worker

SOURCE=b'''import json,pathlib,runpy,sys
context=json.load(sys.stdin)
assert set(context['capabilities']['browser']['operations'])=={'navigate','extract'}
call=runpy.run_path('/workspace/capability_client.py')['call']
assert call('browser.acquire')['ok']
assert call('browser.navigate','validation-catalog')['ok']
result=call('browser.extract')
assert result['ok'] and result['result']['text']=='BROWSER_JS_TOTAL=42'
assert call('put','browser_total',{'total':42})['ok']
pathlib.Path('browser-proof.json').write_text(json.dumps({'total':42,'source':'browser DOM'}))
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'Browser result 42','result':{'total':42,'source':'real browser via mailbox'},'workspace_commit':{'files':['browser-proof.json']}}))
'''


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--recover',action='store_true');parser.add_argument('--public',action='store_true');parser.add_argument('--policy',action='store_true');args=parser.parse_args()
    if args.policy:args.public=True
    root=Path(os.environ['PROVIDER_DATA']);store=Store(root);store.init()
    browser=BrowserAdapter(root)
    profile=PROFILE;expected_total=42;source=SOURCE
    if args.public:
        from provider.browser_composite import CompositeBrowser, PROFILE as PUBLIC_PROFILE
        browser=CompositeBrowser(root);profile=PUBLIC_PROFILE;expected_total=200
        source=SOURCE.replace(b'validation-catalog',b'validation-public-example').replace(
            b"result['result']['text']=='BROWSER_JS_TOTAL=42'",b"result['result']['title']=='Example Domain' and result['result']['status']==200")
        source=source.replace(b'42',b'200')
    implementation='browser-managed-v1'
    if args.policy:
        from provider.browser_published import PublishedBrowser,PROFILE as POLICY_PROFILE,IMPLEMENTATION
        browser=PublishedBrowser(root);profile=POLICY_PROFILE;implementation=IMPLEMENTATION
        source=source.replace(b'validation-public-example',b'https://example.com/')
        source=source.replace(b"assert call('browser.navigate','https://example.com/')['ok']",
            b"assert call('browser.navigate','https://not-allowed.example/')['error']=='BROWSER_POLICY_DENIED'\nassert call('browser.navigate','https://example.com/')['ok']")
    cleanup_diagnostics=[]
    original_cleanup=browser.reconcile_and_destroy
    def cleanup(row):
        try:return original_cleanup(row)
        except Exception as error:
            response=getattr(error,'response',None)
            cleanup_diagnostics.append({'error_type':type(error).__name__,'http_status':getattr(response,'status_code',None)})
            (root/'browser-cleanup-diagnostic.json').write_text(json.dumps(cleanup_diagnostics))
            raise
    browser.reconcile_and_destroy=cleanup
    adapters={'container':DockerAdapter(),'vm':VMAdapter()}
    worker=Worker(store,adapters,capability_adapters={('container','browser'):browser},managed_adapters={(implementation,'container'):browser})
    if args.recover:
        worker.recover()
        counts={'unreleased_main':len(store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")),
                'unreleased_children':len(store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")),
                'managed_instances':sum(len(a.list_managed()) for a in adapters.values())}
        if args.public:counts['networks']=len(browser.client.networks.list(filters={'label':'agentone.component=private-network'}))
        (root/'browser-recovery.json').write_text(json.dumps({'passed':not any(counts.values()),**counts}))
        assert not any(counts.values());return
    # Explicit candidate-only host catalog. Never loaded by production entrypoints.
    import provider.infra_configuration as configuration
    original=infrastructure_catalog()
    configuration.catalog=lambda:original|{'profiles':original['profiles']+[{'name':'browser-fixed-candidate','version':'1',**profile}]}
    CAPABILITIES['browser']=CAPABILITIES['browser']|{'state':'implemented','implementation_id':implementation}
    HARNESS['byo-python-v2']['native_operations']['browser']=['navigate','extract']
    IMPLEMENTATIONS[implementation]={'purpose':'browser','operations':['navigate','extract'],'adapter_sha256':browser.implementation_sha256}|({'policy_contract':'https-hosts-v1','profile_ref':profile['profile_ref']} if args.policy else {})
    owner='v33b2-'+secrets.token_hex(4)
    store.seed_users({owner:{'role':'user','token':secrets.token_urlsafe(32),'grants':['register','publish','invoke','workspace_write','platform:manage','capability:browser']}})
    infra=InfraControl(store)
    provider=infra.create_provider(owner,{'name':'Browser chain candidate','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['vm','container']},'provider')
    infra.provider_action(owner,provider['id'],{'action':'verify','expected_revision':0},'verify')
    templates=[]
    for index in [0,2]:
        template=infra.create_template(owner,provider['id'],original['profiles'][index],'main-'+str(index))
        infra.template_action(owner,template['id'],{'action':'verify','expected_revision':0},'verify-'+str(index));templates.append(template)
    template=infra.create_template(owner,provider['id'],{'name':'browser-candidate','version':'1',**profile},'browser')
    infra.template_action(owner,template['id'],{'action':'verify','expected_revision':0},'verify-browser')
    infra.provider_action(owner,provider['id'],{'action':'enable','expected_revision':1},'enable')
    c=catalog()
    operations={'workspace':['read_file','write_file','summarize_csv'],'memory':['get','put'],'browser':['navigate','extract']}
    declaration={'harness_id':'byo-python-v2','protocol':'agentone-conversation-v2','dependency_profile':'stdlib-v1','catalog_sha256':c['catalog_sha256'],
        'capabilities':[{'capability_id':kind,'implementation_id':c['capabilities'][kind]['implementation_id'],'operations':ops} for kind,ops in operations.items()]}
    body={'name':'Browser VM chain','mode':'byo','source_b64':base64.b64encode(source).decode(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'',
          'policy':{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':[],'model':False},
          'harness':{'template_id':templates[-1]['id'],'declaration':declaration,'managed_templates':{'browser':template['id']}}}
    if args.policy:body['harness']['browser_policy']={'allowed_hosts':['example.com']}
    drafts=Drafts(store);domain=Conversations(store)
    draft=drafts.create(owner,body,'draft');publication=drafts.release(owner,draft['id'],0,'publish','release')['publication']
    conv=domain.create(owner,publication['id'],'conversation')
    turn=domain.submit(owner,conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'Validate the isolated browser capability.'}},'turn')
    monitor=HealthMonitor(store);monitor.start()
    try:
        execution,lease=store.admit();assert execution['id']==turn['execution_id']
        worker.run_one(execution,lease)
        state=store.query('SELECT state,error FROM infra_executions WHERE id=?',(execution['id'],))[0]
        assert state['state']=='SUCCEEDED',str(state)
        files=AgentDomain(store).get_workspace(owner,conv['workspace_id'])['files']
        assert 'browser-proof.json' in files
        assert json.loads(base64.b64decode(files['browser-proof.json']))['total']==expected_total
        calls=store.query('SELECT seq,op,status FROM managed_tool_calls ORDER BY seq')
        expected_calls=[{'seq':2,'op':'browser.navigate','status':'FAILED'},{'seq':3,'op':'browser.navigate','status':'OK'},{'seq':4,'op':'browser.extract','status':'OK'}] if args.policy else [{'seq':2,'op':'browser.navigate','status':'OK'},{'seq':3,'op':'browser.extract','status':'OK'}]
        assert calls==expected_calls
        memory_sequence=5 if args.policy else 4
        memory=store.query('SELECT seq FROM capability_calls');assert memory==[{'seq':memory_sequence}]
        initial_cleanup_failed=len(store.query("SELECT id FROM capability_resource_leases WHERE state='CLEANUP_FAILED'"))
        if initial_cleanup_failed:worker.recover()
        children=store.query('SELECT runtime_kind,purpose,state FROM capability_resource_leases')
        assert children==[{'runtime_kind':'container','purpose':'browser','state':'RELEASED'}]
        assert not store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")
        assert all(not a.list_managed() for a in adapters.values())
        # Real cancellation after a real navigation, before any page result or
        # successful turn state can be returned to the VM guest.
        cancelled=domain.create(owner,publication['id'],'cancel-conversation')
        cancel_turn=domain.submit(owner,cancelled['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'Validate cancellation after browser navigation.'}},'cancel-turn')
        cancel_execution,cancel_lease=store.admit();assert cancel_execution['id']==cancel_turn['execution_id']
        original_command=browser.command
        def cancel_after_navigation(row,operation):
            result=original_command(row,operation)
            if row['execution_id']==cancel_execution['id'] and operation=='navigate_fixture':store.cancel(cancel_execution['id'])
            return result
        if args.policy:
            original_navigate=browser.navigate
            def cancel_after_url_navigation(row,target):
                result=original_navigate(row,target)
                if row['execution_id']==cancel_execution['id']:store.cancel(cancel_execution['id'])
                return result
            browser.navigate=cancel_after_url_navigation
        else:browser.command=cancel_after_navigation
        worker.run_one(cancel_execution,cancel_lease)
        cancel_state=store.query('SELECT state,error FROM infra_executions WHERE id=?',(cancel_execution['id'],))[0]
        assert cancel_state['state']=='CANCELED'
        worker.recover()
        assert not AgentDomain(store).get_workspace(owner,cancelled['workspace_id'])['files']
        assert not store.query('SELECT seq FROM capability_calls WHERE execution_id=?',(cancel_execution['id'],))
        assert not store.query('SELECT execution_id FROM conversation_results WHERE execution_id=?',(cancel_execution['id'],))
        assert not store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")
        assert not store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")
        assert all(not a.list_managed() for a in adapters.values())
        report={'passed':True,'scope':'real VM BYO -> SDK/mailbox -> independent sandboxed offline Chromium -> VM result/Workspace',
                'execution_state':state['state'],'main_runtime':'vm','browser_runtime':'container','dynamic_dom_total':42,
                'managed_calls':calls,'shared_memory_sequence':memory_sequence,'workspace_artifact_verified':True,
                'initial_cleanup_failed':initial_cleanup_failed,'cleanup_diagnostics':cleanup_diagnostics,
                'cancel_after_real_navigation':{'state':cancel_state['state'],'no_turn_result':True,'no_memory_write':True,'no_workspace_commit':True,'main_and_child_released':True},
                'unreleased_main':0,'unreleased_children':0,'managed_instances':0,'model_calls':0,'external_navigation':False}
        if args.public:
            report.pop('dynamic_dom_total')
            report.update(scope='real VM BYO -> SDK/mailbox -> ManagedResources/ManagedTools -> composite public Chromium -> Memory/Workspace',public_http_status=200,external_navigation=True,
                          network_count_after=len(browser.client.networks.list(filters={'label':'agentone.component=private-network'})))
            assert report['network_count_after']==0
        if args.policy:
            policy_rows=store.query('SELECT binding_json FROM publication_harness WHERE publication_id=?',(publication['id'],))
            frozen=json.loads(policy_rows[0]['binding_json'])['managed']['bindings']['browser']['browser_policy']
            assert frozen=={'allowed_hosts':['example.com']}
            report.update(browser_policy=frozen,policy_from_publication=True,guest_url_navigation=True,
                          policy_denial_before_success=True)
        (root/'browser-agent-result.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:monitor.stop()


if __name__=='__main__':main()
