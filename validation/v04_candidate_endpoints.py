"""Bounded real VM/HTTP Endpoint run. Only synthetic data leaves as assertions."""
import argparse,base64,hashlib,json,os,secrets,socket,subprocess,sys,threading,time
from pathlib import Path
from urllib.request import Request,urlopen,build_opener,ProxyHandler
from urllib.error import HTTPError
from provider.db import Store
from provider.worker import Worker
from provider.vm import VMAdapter
from provider.adapter import DockerAdapter

SOURCE=b'''import json,pathlib,runpy,sys,time
c=json.load(sys.stdin);call=runpy.run_path('/workspace/capability_client.py')['call']
previous=call('get','counter');n=previous['value']['n'] if previous['found'] else 0
assert call('put','counter',{'n':n+1})['ok']
mode=c['input']['text']
if mode in ('cancel','hard'):time.sleep(90)
if mode=='fail':
 pathlib.Path('must-not-commit.txt').write_text('scratch')
 raise SystemExit(7)
proof={'marker':c['snapshot']['system'],'publication_id':c['publication_id'],'count':n+1}
pathlib.Path('endpoint-proof.json').write_text(json.dumps(proof))
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'public endpoint proof','result':proof,'workspace_commit':{'files':['endpoint-proof.json']}}))
'''


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--recover',action='store_true');parser.add_argument('--worker');args=parser.parse_args()
    store=Store();store.init();adapters={'container':DockerAdapter(),'vm':VMAdapter()};worker=Worker(store,adapters)
    root=store.root
    def clean_counts():
        return {'unreleased_main':len(store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")),'unreleased_children':len(store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")),'managed_instances':sum(len(a.list_managed()) for a in adapters.values()),'private_networks':len(adapters['container'].client.networks.list(filters={'label':'agentone.component=private-network'}))}
    if args.recover:
        worker.recover();counts=clean_counts();assert not any(counts.values()),counts
        (root/'endpoint-recovery.json').write_text(json.dumps({'passed':True,**counts}));return
    if args.worker:
        execution=store.query('SELECT * FROM infra_executions WHERE id=?',(args.worker,))[0]
        lease=store.query('SELECT * FROM runtime_leases WHERE execution_id=?',(args.worker,))[0]
        worker.run_one(execution,lease);return
    from provider.infra_control import InfraControl
    from provider.infra_configuration import catalog as infra_catalog
    from provider.harness_contract import catalog
    from provider.health_monitor import HealthMonitor
    owner='v42c-'+secrets.token_hex(5);token=secrets.token_urlsafe(32)
    grants=['register','publish','invoke','workspace_write','platform:manage','model:deepseek-anthropic-v1']
    store.seed_users({owner:{'role':'user','token':token,'grants':grants}})
    infra=InfraControl(store);provider=infra.create_provider(owner,{'name':'Endpoint candidate VM','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['vm']},'provider')
    infra.provider_action(owner,provider['id'],{'action':'verify','expected_revision':0},'verify')
    template=infra.create_template(owner,provider['id'],infra_catalog()['profiles'][2],'template')
    infra.template_action(owner,template['id'],{'action':'verify','expected_revision':0},'verify-template')
    infra.provider_action(owner,provider['id'],{'action':'enable','expected_revision':1},'enable')
    c=catalog()
    def body(standard=False,marker='release-A'):
        ops={'model':['call']} if standard else {'workspace':['write_file'],'memory':['get','put']}
        declaration={'harness_id':'standard-loop-v1' if standard else 'byo-python-v2','protocol':'agentone-conversation-v2','dependency_profile':'stdlib-v1','catalog_sha256':c['catalog_sha256'],'capabilities':[{'capability_id':kind,'implementation_id':c['capabilities'][kind]['implementation_id'],'operations':operations} for kind,operations in ops.items()]}
        return {'name':'Public Endpoint arithmetic' if standard else 'Public Endpoint proof','mode':'configured' if standard else 'byo','source_b64':'' if standard else base64.b64encode(SOURCE).decode(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'For the fixed public input, answer 42. Do not use tools.' if standard else marker,'policy':{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':[] if standard else ['get','put'],'mcp_tools':[],'model':standard},'harness':{'template_id':template['id'],'declaration':declaration}}
    credentials=root/'candidate-users.json';credentials.write_text(json.dumps({owner:{'role':'user','token':token,'grants':grants}}));os.environ['PROVIDER_USERS']=str(credentials)
    from provider import api
    import uvicorn
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    server=uvicorn.Server(uvicorn.Config(api.app,host='127.0.0.1',port=port,log_level='warning',access_log=False))
    thread=threading.Thread(target=server.run,daemon=True);thread.start()
    until=time.monotonic()+10
    while not server.started:
        assert time.monotonic()<until;time.sleep(.05)
    http=build_opener(ProxyHandler({}));prefix='http://127.0.0.1:'+str(port)
    def request(path,body=None,key=None,expected=None):
        headers={'Authorization':'Bearer '+token}
        if key:headers['Idempotency-Key']=key
        if body is not None:headers['Content-Type']='application/json'
        req=Request(prefix+path,data=None if body is None else json.dumps(body).encode(),headers=headers,method='GET' if body is None else 'POST')
        try:
            with http.open(req,timeout=20) as response:status=response.status;value=json.load(response)
        except HTTPError as error:status=error.code;value=json.load(error)
        if expected is not None:assert status==expected,(status,expected,path)
        else:assert status<300,(status,path)
        return value
    monitor=HealthMonitor(store);monitor.start();report={'cases':{},'scope':'real loopback HTTP, real VM and one bounded standard model task; synthetic inputs only'}
    active_child=None
    try:
        hd=request('/agentone/v4/harness-definitions',{'name':'Endpoint application','description':'Fixed public acceptance input','body':body()},'definition')
        hv=request('/agentone/v4/harness-definitions/'+hd['id']+'/versions',{'expected_revision':0},'version')
        draft=request('/agentone/v4/harness-definitions/versions/'+hv['id']+'/instances',{'name':'Endpoint Agent'},'instance')
        pub=request('/agentone/v2/drafts/'+draft['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'publish-A')['publication']
        d=request('/agentone/v4/deployments',{'name':'Fixed public service','publication_id':pub['id']},'deployment');endpoint=d['endpoint_path']
        def new(key):return request(endpoint+'/conversations',{},key)
        def view(conv):return request(endpoint+'/conversations/'+conv['conversation_id'])
        def payload(conv,mode):
            v=view(conv);return {'expected_version':v['version'],'expected_workspace_revision':v['workspace_revision'],'input':{'text':mode}}
        def counter(conv):
            cid=conv['conversation_id'];rows=store.query("SELECT m.value_json FROM memory_documents m JOIN conversations c ON c.memory_id=m.namespace_id WHERE c.id=? AND m.key='counter'",(cid,))
            return json.loads(rows[0]['value_json'])['n'] if rows else 0
        def proof(conv):
            cid=conv['conversation_id'];row=store.query('SELECT w.files_json FROM workspace_snapshots w JOIN conversations c ON c.workspace_id=w.workspace_id JOIN agent_workspaces a ON a.id=w.workspace_id AND a.revision=w.revision WHERE c.id=?',(cid,))[0]
            raw=json.loads(row['files_json']).get('endpoint-proof.json')
            return json.loads(base64.b64decode(raw)) if raw else None
        def execute(conv,mode,key,expected='SUCCEEDED'):
            nonlocal active_child
            p=payload(conv,mode);turn=request(endpoint+'/conversations/'+conv['conversation_id']+'/turns',p,key)
            e,lease=store.admit();assert e['id']==turn['execution_id']
            before=counter(conv);last_proof=proof(conv)
            active_child=subprocess.Popen([sys.executable,'-B','-m','validation.v04_candidate_endpoints','--worker',e['id']])
            if mode in ('cancel','hard'):
                until=time.monotonic()+150
                while counter(conv)!=before+1:
                    assert active_child.poll() is None,'Guest ended before injection';assert time.monotonic()<until,'Guest proof timeout';time.sleep(.2)
                if mode=='cancel':request('/agentone/v2/conversations/'+conv['conversation_id']+'/turns/'+turn['id']+'/cancel',{})
                else:
                    active_child.kill();active_child.wait(timeout=10);active_child=None
                    assert clean_counts()['unreleased_main']>0,'Hard interruption missed live lease'
                    subprocess.run([sys.executable,'-B','-m','validation.v04_candidate_endpoints','--recover'],check=True,timeout=120)
            if active_child is not None:active_child.wait(timeout=240);assert active_child.returncode==0;active_child=None
            current=view(conv);t=next(t for t in current['turns'] if t['id']==turn['id']);assert t['state']==expected,(mode,t['state'])
            assert not any(clean_counts().values()),clean_counts()
            if expected=='SUCCEEDED':assert proof(conv)['publication_id']==conv['publication_id']
            else:assert proof(conv)==last_proof and not store.query('SELECT execution_id FROM conversation_results WHERE execution_id=?',(e['id'],))
            replay=request(endpoint+'/conversations/'+conv['conversation_id']+'/turns',p,key);assert replay['id']==turn['id']
            report['cases'][key]={'state':t['state'],'generation':current['generation'],'memory_count':counter(conv),'workspace_committed':expected=='SUCCEEDED','fixed_publication':current['publication_id']==conv['publication_id'],'replay_same_turn':True,'lease_released':True}
            return e['id']
        a=new('session-A');assert not store.query('SELECT id FROM infra_executions')
        execute(a,'normal','A-first');assert proof(a)['marker']=='release-A' and counter(a)==1
        bbody=body(marker='release-B')
        request('/agentone/v2/drafts/'+draft['id'],{'expected_revision':0,'body':bbody},'edit-B')
        pb=request('/agentone/v2/drafts/'+draft['id']+'/releases',{'expected_revision':1,'purpose':'publish'},'publish-B')['publication']
        switched=request('/agentone/v4/deployments/'+d['id']+'/targets',{'expected_revision':0,'publication_id':pb['id']},'switch')
        assert switched['endpoint_path']==endpoint and switched['generation']==2
        execute(a,'normal','A-after-switch');assert proof(a)['marker']=='release-A' and counter(a)==2
        b=new('session-B');execute(b,'normal','B-first');assert proof(b)['marker']=='release-B' and counter(b)==1
        rolled=request('/agentone/v4/deployments/'+d['id']+'/targets',{'expected_revision':1,'publication_id':pub['id']},'rollback')
        assert rolled['generation']==3 and rolled['endpoint_path']==endpoint
        r=new('session-rollback');execute(r,'normal','rollback-first');assert proof(r)['marker']=='release-A'
        request('/agentone/v4/deployments/'+d['id']+'/status',{'expected_revision':2,'enabled':False},'disable')
        request(endpoint+'/conversations',{},'disabled-create',409)
        request(endpoint+'/conversations/'+a['conversation_id']+'/turns',payload(a,'normal'),'disabled-turn',409)
        request('/agentone/v4/deployments/'+d['id']+'/status',{'expected_revision':3,'enabled':True},'enable')
        with store.tx() as con:con.execute("DELETE FROM owner_grants WHERE owner=? AND permission='invoke'",(owner,))
        request(endpoint+'/conversations',{},'session-A',403)
        store.seed_users({owner:{'role':'user','token':token,'grants':grants}})
        report['admission_guards']={'disabled_create_and_turn_denied':True,'revoked_replay_denied':True}
        execute(a,'cancel','cancel',expected='CANCELED');execute(a,'fail','guest-failure',expected='FAILED')
        execute(a,'hard','worker-interruption',expected='FAILED');execute(a,'normal','after-recovery')
        assert proof(a)['marker']=='release-A' and counter(a)==6
        std=request('/agentone/v2/drafts',body(standard=True),'standard-draft')
        sp=request('/agentone/v2/drafts/'+std['id']+'/releases',{'expected_revision':0,'purpose':'publish'},'standard-pub')['publication']
        sd=request('/agentone/v4/deployments',{'name':'Standard public service','publication_id':sp['id']},'standard-service')
        sc=request(sd['endpoint_path']+'/conversations',{},'standard-session')
        # Model mode has no Memory/Workspace tools; execute through the same HTTP admission.
        t=request(sd['endpoint_path']+'/conversations/'+sc['conversation_id']+'/turns',{'expected_version':0,'expected_workspace_revision':0,'input':{'text':'What is 6 times 7? Reply 42.'}},'standard-turn')
        e,l=store.admit();assert e['id']==t['execution_id'];worker.run_one(e,l)
        sv=request(sd['endpoint_path']+'/conversations/'+sc['conversation_id']);assert sv['turns'][0]['state']=='SUCCEEDED'
        output=json.loads(store.query('SELECT output_json FROM conversation_results WHERE execution_id=?',(e['id'],))[0]['output_json']);assert '42' in output['assistant_message']
        models=store.query("SELECT status,response_json FROM external_calls WHERE execution_id=? AND kind='model'",(e['id'],));assert 1<=len(models)<=6
        assert all(m['status']=='OK' and json.loads(m['response_json']).get('real_model_call') for m in models)
        report['standard_model']={'state':'SUCCEEDED','real_model_calls':len(models),'public_arithmetic_checked':True,'loop_owner':sp['harness']['loop_owner']}
        report['total_executions']=len(store.query('SELECT id FROM infra_executions'));assert report['total_executions']==9
        report['harness_origin_retained']=request('/agentone/v2/drafts/'+draft['id'])['harness_origin']['harness_version_id']==hv['id'];assert report['harness_origin_retained']
        report['cleanup']=clean_counts();assert not any(report['cleanup'].values());report['passed']=True
        (root/'endpoint-result.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:
        if active_child is not None and active_child.poll() is None:active_child.kill();active_child.wait(timeout=10)
        monitor.stop();server.should_exit=True;thread.join(5)

if __name__=='__main__':main()
