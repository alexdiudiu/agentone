"""Real VM SDK/mailbox -> host-only TLS MCP connection -> Memory/Workspace."""
import argparse,base64,json,os,secrets,socket,subprocess,time
from pathlib import Path
from provider.adapter import DockerAdapter
from provider.agent_domain import AgentDomain
from provider.conversations import Conversations
from provider.db import Store,Conflict
from provider.drafts import Drafts
from provider.harness_contract import CAPABILITIES,catalog
from provider.health_monitor import HealthMonitor
from provider.infra_configuration import catalog as infrastructure_catalog
from provider.infra_control import InfraControl
from provider.mcp_remote_backend import RemoteConnection,RemoteMCPBackend
from provider.mcp_remote_bindings import BACKENDS
from provider.mcp_remote_contract import CONNECTION_ID
from provider.mcp_remote_calls import RemoteMCPCalls
from provider.vm import VMAdapter
from provider.worker import Worker

SOURCE=b'''import json,pathlib,runpy,sys
context=json.load(sys.stdin)
assert context['capabilities']['mcp_remote']['operations']==['runtime_info','workspace_rules']
call=runpy.run_path('/workspace/capability_client.py')['call']
mode=context['input']['text']
if mode=='normal':
 listing=call('mcp_remote.list');assert listing['ok'] and len(listing['tools'])==2
 response=call('mcp_remote.call','runtime_info',{'kind':'vm'})
 assert response['ok'] and response['result']['memory_mb']==768
 assert call('put','remote_memory',{'memory_mb':768})['ok']
 pathlib.Path('remote-proof.json').write_text(json.dumps(response['result']))
 files=['remote-proof.json']
else:
 response=call('mcp_remote.call','workspace_rules',{})
 assert response['error']=='RESULT_UNKNOWN'
 files=[]
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'Remote validation complete','result':{'mode':mode},'workspace_commit':{'files':files}}))
'''


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--recover',action='store_true');args=parser.parse_args()
    root=Path(os.environ['PROVIDER_DATA']);store=Store(root);store.init();adapters={'container':DockerAdapter(),'vm':VMAdapter()};worker=Worker(store,adapters)
    def counts():return {'unreleased_main':len(store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")),'unreleased_children':len(store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")),'managed_instances':sum(len(a.list_managed()) for a in adapters.values())}
    if args.recover:
        worker.recover();value=counts();assert not any(value.values()),str(value);(root/'remote-agent-recovery.json').write_text(json.dumps({'passed':True,**value}));return
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    token=secrets.token_urlsafe(24);pki=root/'remote-pki';metrics=root/'remote-metrics.jsonl'
    config={'mode':'timeout','token':token,'port':port,'metrics':str(metrics),'cert':str(pki/'server.pem'),'key':str(pki/'server.key')}
    log=(root/'remote-fixture.log').open('wb')
    fixture=subprocess.Popen(['/opt/mcp-venv/bin/python','-I','-B',str(Path(__file__).with_name('v03_remote_mcp_fixture.py'))],stdin=subprocess.PIPE,stdout=log,stderr=log)
    fixture.stdin.write((json.dumps(config)+'\n').encode());fixture.stdin.close()
    monitor=HealthMonitor(store);original_call=RemoteMCPCalls.call
    try:
        until=time.monotonic()+10
        while time.monotonic()<until:
            assert fixture.poll() is None,'Fixture startup failed'
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.1):break
            except OSError:time.sleep(.05)
        else:raise TimeoutError('Fixture startup timed out')
        url='https://127.0.0.1:'+str(port)+'/mcp'
        backend=RemoteMCPBackend(RemoteConnection(url,token,ca_pem=(pki/'ca.pem').read_text()))
        BACKENDS[CONNECTION_ID]=backend;CAPABILITIES['mcp_remote']=CAPABILITIES['mcp_remote']|{'state':'implemented'}
        owner='v33c3b-'+secrets.token_hex(4)
        store.seed_users({owner:{'role':'user','token':secrets.token_urlsafe(32),'grants':['register','publish','invoke','workspace_write','platform:manage','capability:mcp_remote']}})
        infra=InfraControl(store);profiles=infrastructure_catalog()['profiles']
        provider=infra.create_provider(owner,{'name':'Remote chain candidate','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['vm']},'provider')
        infra.provider_action(owner,provider['id'],{'action':'verify','expected_revision':0},'verify')
        template=infra.create_template(owner,provider['id'],profiles[2],'main')
        infra.template_action(owner,template['id'],{'action':'verify','expected_revision':0},'verify-main')
        infra.provider_action(owner,provider['id'],{'action':'enable','expected_revision':1},'enable')
        c=catalog();operations={'workspace':['write_file'],'memory':['get','put'],'mcp_remote':['runtime_info','workspace_rules']}
        declaration={'harness_id':'byo-python-v2','protocol':'agentone-conversation-v2','dependency_profile':'stdlib-v1','catalog_sha256':c['catalog_sha256'],'capabilities':[{'capability_id':k,'implementation_id':c['capabilities'][k]['implementation_id'],'operations':ops} for k,ops in operations.items()]}
        body={'name':'Remote MCP VM chain','mode':'byo','source_b64':base64.b64encode(SOURCE).decode(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'',
              'policy':{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':[],'model':False},'harness':{'template_id':template['id'],'declaration':declaration}}
        drafts=Drafts(store);domain=Conversations(store);draft=drafts.create(owner,body,'draft');pub=drafts.release(owner,draft['id'],0,'publish','release')['publication']
        report={'scope':'real VM -> SDK/mailbox -> fixed host TLS MCP -> Memory/Workspace; no model','cases':{}}
        monitor.start()
        for mode in ['normal','unknown','cancel']:
            conv=domain.create(owner,pub['id'],mode);turn=domain.submit(owner,conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':mode}},mode)
            execution,lease=store.admit();assert execution['id']==turn['execution_id']
            verify={'unknown_replay_blocked':False,'next_sequence_blocked':False}
            def dispatch(self,eid,lid,request,check=lambda:None):
                def checked():
                    events=metrics.read_text() if metrics.exists() else ''
                    if mode=='cancel' and events.count('workspace_rules')>=2:store.cancel(eid)
                    check()
                response=original_call(self,eid,lid,request,checked)
                if mode=='unknown' and response.get('error')=='RESULT_UNKNOWN':
                    assert original_call(self,eid,lid,request)['error']=='RESULT_UNKNOWN';verify['unknown_replay_blocked']=True
                    try:original_call(self,eid,lid,request|{'seq':request['seq']+1})
                    except Conflict:verify['next_sequence_blocked']=True
                    else:raise AssertionError('Unknown sequence advanced')
                return response
            RemoteMCPCalls.call=dispatch
            worker.run_one(execution,lease);RemoteMCPCalls.call=original_call
            state=store.query('SELECT state,error FROM infra_executions WHERE id=?',(execution['id'],))[0];assert state['state']==('CANCELED' if mode=='cancel' else 'SUCCEEDED'),str(state)
            files=AgentDomain(store).get_workspace(owner,conv['workspace_id'])['files'];calls=store.query('SELECT seq,kind,status FROM external_calls WHERE execution_id=? ORDER BY seq',(execution['id'],))
            if mode=='normal':
                assert json.loads(base64.b64decode(files['remote-proof.json']))['memory_mb']==768
                assert store.query('SELECT seq FROM capability_calls WHERE execution_id=?',(execution['id'],))==[{'seq':3}]
                assert [r['status'] for r in calls]==['OK','OK']
            else:
                assert not files and not store.query('SELECT seq FROM capability_calls WHERE execution_id=?',(execution['id'],))
                assert calls==[{'seq':1,'kind':'mcp_remote','status':'PENDING'}]
                if mode=='unknown':assert all(verify.values())
                if mode=='cancel':assert not store.query('SELECT execution_id FROM conversation_results WHERE execution_id=?',(execution['id'],))
            value=counts();assert not any(value.values()),str(value)
            report['cases'][mode]={'state':state['state'],'calls':calls,'workspace_verified':mode=='normal','no_workspace_commit':mode!='normal',**verify,**value}
        events=[json.loads(line) for line in metrics.read_text().splitlines()]
        assert sum(e.get('tool')=='runtime_info' for e in events)==1
        assert sum(e.get('tool')=='workspace_rules' for e in events)==2
        for table,column in [('publication_harness','binding_json'),('infra_executions','request_json'),('events','detail'),('external_calls','response_json')]:
            data=json.dumps(store.query('SELECT '+column+' FROM '+table));assert token not in data and url not in data
        report.update(passed=True,tls_verified=True,guest_has_no_endpoint_or_token=True,credential_absent_from_bindings_receipts_and_audit=True,tool_dispatches={'runtime_info':1,'workspace_rules':2},model_calls=0)
        (root/'remote-agent-result.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:
        RemoteMCPCalls.call=original_call;monitor.stop();fixture.kill();fixture.wait(timeout=5);log.close()

if __name__=='__main__':main()
