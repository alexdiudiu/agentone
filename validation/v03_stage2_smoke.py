"""Live staged deployment checks. Reads credentials in-container; exports status only."""
import argparse,base64,json,secrets,time
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler
from urllib.error import HTTPError
from provider.db import Store
from provider.agent_domain import AgentDomain

SOURCE=b'''import json,pathlib,runpy,sys
c=json.load(sys.stdin)
call=runpy.run_path('/workspace/capability_client.py')['call']
assert call('put','stage_proof',{'total':42})['ok']
pathlib.Path('stage-proof.json').write_text(json.dumps({'total':42}))
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'Stage proof 42','result':{'total':42},'workspace_commit':{'files':['stage-proof.json']}}))
'''


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--bootstrap',action='store_true');parser.add_argument('--owner',default='v03-stage-check');args=parser.parse_args()
    users=json.loads(Path('/run/secrets/users.json').read_text());opener=build_opener(ProxyHandler({}));runid='stage-'+secrets.token_hex(6)
    def call(owner,path,body=None):
        headers={'Authorization':'Bearer '+users[owner]['token']}
        if body is not None:headers.update({'Content-Type':'application/json','Idempotency-Key':runid+'-'+secrets.token_hex(4)})
        req=Request('http://127.0.0.1:18100'+path,data=json.dumps(body).encode() if body is not None else None,headers=headers)
        with opener.open(req,timeout=90) as response:return json.load(response)
    platform='/agentone/v3/platform';owner='v02-reviewer';test=args.owner;report={}
    try:call('v02-developer',platform+'/providers')
    except HTTPError as error:assert error.code==403;report['developer_management_denied']=True
    else:raise AssertionError('Developer can manage platform')
    if args.bootstrap:
        existing=call(owner,platform+'/providers')
        if existing:
            assert len(existing)==1 and existing[0]['config_ref']=='local-lab' and set(existing[0]['runtime_kinds'])=={'container','microvm','vm'}
            provider=call(owner,platform+'/providers/'+existing[0]['id']+'/actions',{'action':'verify','expected_revision':existing[0]['revision']})
            templates=call(owner,platform+'/providers/'+provider['id']+'/templates')
            assert len(templates)==3 and all(t['state']=='READY' and t['purpose']=='agent' for t in templates)
        else:
            provider=call(owner,platform+'/providers',{'name':'Existing local infrastructure','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['container','microvm','vm']})
            provider=call(owner,platform+'/providers/'+provider['id']+'/actions',{'action':'verify','expected_revision':0});assert provider['health']=='HEALTHY'
            config=call(owner,platform+'/configuration')
            for profile in config['profiles']:
                template=call(owner,platform+'/providers/'+provider['id']+'/templates',profile)
                call(owner,platform+'/templates/'+template['id']+'/actions',{'action':'verify','expected_revision':0})
            provider=call(owner,platform+'/providers/'+provider['id']+'/actions',{'action':'enable','expected_revision':provider['revision']})
        assert provider['state']=='ACTIVE' and provider['health']=='HEALTHY';report['provider_and_three_templates_enabled']=True
    providers=call(owner,platform+'/providers');assert len(providers)==1 and providers[0]['state']=='ACTIVE'
    templates=call(test,'/agentone/v3/harness/templates');assert {x['runtime_kind'] for x in templates}=={'vm','microvm','container'}
    cap=call(test,'/agentone/v3/harness/catalog')
    assert all(cap['capabilities'][k]['state']=='planned' for k in ['browser','code_execution','mcp_remote','memory_longterm'])
    report['unreleased_capabilities_still_disabled']=True
    def wait(eid):
        until=time.monotonic()+180
        while time.monotonic()<until:
            result=call(test,'/api/v1/executions/'+eid)
            if result['state'] in ('SUCCEEDED','FAILED','CANCELED'):
                assert result['state']=='SUCCEEDED',result['state'];return result['state']
            time.sleep(.5)
        raise TimeoutError('Smoke execution deadline')
    report['fixed_backends']={}
    for kind in ['container','microvm','vm']:
        execution=call(test,'/api/v1/executions',{'runtime_kind':kind,'task_kind':'csv_summary','timeout_seconds':120})
        report['fixed_backends'][kind]=wait(execution['id'])
    selected={'workspace':['write_file'],'memory':['get','put']}
    declaration={'harness_id':'byo-python-v2','protocol':'agentone-conversation-v2','dependency_profile':'stdlib-v1','catalog_sha256':cap['catalog_sha256'],'capabilities':[{'capability_id':k,'implementation_id':cap['capabilities'][k]['implementation_id'],'operations':v} for k,v in selected.items()]}
    body={'name':'Stage deployment proof','mode':'byo','source_b64':base64.b64encode(SOURCE).decode(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'','policy':{'runtime_kind':'vm','timeout_seconds':120,'memory_operations':['get','put'],'mcp_tools':[],'model':False},'harness':{'template_id':next(t['id'] for t in templates if t['runtime_kind']=='vm'),'declaration':declaration}}
    domain='/agentone/v2'
    draft=call(test,domain+'/drafts',body)
    publication=call(test,domain+'/drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'})['publication']
    conv=call(test,domain+'/publications/'+publication['id']+'/conversations',{})
    turn=call(test,domain+'/conversations/'+conv['id']+'/turns',{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'Fixed stage validation'}})
    wait(turn['execution_id'])
    store=Store();files=AgentDomain(store).get_workspace(test,conv['workspace_id'])['files'];assert json.loads(base64.b64decode(files['stage-proof.json']))=={'total':42}
    with store.tx() as con:
        assert json.loads(con.execute('SELECT value_json FROM memory_documents WHERE namespace_id=? AND key=?',(conv['memory_id'],'stage_proof')).fetchone()[0])=={'total':42}
        report['schema']=con.execute('SELECT max(version) FROM schema_version').fetchone()[0]
    # Exercise a fresh conversation on the immutable preview.1 publication.
    old_owner='v03-stage-482e6fd96ddb'
    old=store.query('SELECT p.id FROM conversation_publications p JOIN publication_harness h ON h.publication_id=p.id WHERE p.owner=? ORDER BY p.created_at LIMIT 1',(old_owner,))[0]
    old_conv=call(old_owner,domain+'/publications/'+old['id']+'/conversations',{})
    old_turn=call(old_owner,domain+'/conversations/'+old_conv['id']+'/turns',{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'Fixed compatibility proof'}})
    until=time.monotonic()+180
    while time.monotonic()<until:
        result=call(old_owner,'/api/v1/executions/'+old_turn['execution_id'])
        if result['state'] in ('SUCCEEDED','FAILED','CANCELED'):
            assert result['state']=='SUCCEEDED';break
        time.sleep(.5)
    else:raise TimeoutError('Compatibility smoke deadline')
    old_files=AgentDomain(store).get_workspace(old_owner,old_conv['workspace_id'])['files']
    assert json.loads(base64.b64decode(old_files['stage-proof.json']))=={'total':42}
    report['old_pinned_publication_vm_passed']=True
    lm='/agentone/v3/agents/'+publication['product_id']+'/long-memory'
    call(test,lm+'/actions',{'action':'create'})
    saved=call(test,lm+'/actions',{'action':'put','record_key':'stage_proof','expected_revision':0,'value':{'total':42}})
    assert saved['applied_revision']==1
    assert call(test,lm+'/lookup',{'record_key':'stage_proof'})['value']=={'total':42}
    assert call(test,lm+'/lookup',{'record_key':'stage_proof','view':'provenance'})['origin']['verified']
    try:call(test,lm+'/actions',{'action':'put','record_key':'stage_proof','expected_revision':0,'value':{'total':43}})
    except HTTPError as error:assert error.code==409
    else:raise AssertionError('Memory CAS did not reject stale update')
    deleted=call(test,lm+'/actions',{'action':'delete','record_key':'stage_proof','expected_revision':1})
    assert deleted['applied_revision']==2
    assert call(test,lm+'/lookup',{'record_key':'stage_proof'})['state']=='DELETED'
    try:call('v02-reviewer',lm)
    except HTTPError as error:assert error.code in (403,404)
    else:raise AssertionError('Administrator read foreign memory')
    report['memory_control_plane_cas_source_delete_isolation']=True
    until=time.monotonic()+20
    while time.monotonic()<until and store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'"):time.sleep(.2)
    assert not store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")
    assert not store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")
    report.update(harness_vm_memory_workspace_passed=True,model_calls=0,unreleased_leases=0,passed=True)
    print(json.dumps(report))

if __name__=='__main__':main()
