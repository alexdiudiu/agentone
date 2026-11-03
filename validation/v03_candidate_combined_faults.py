"""Real VM, Browser/code children and TLS MCP cancellation/crash. No models."""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import time

from provider.adapter import DockerAdapter
from provider.agent_domain import AgentDomain
from provider.browser_published import PublishedBrowser, PROFILE as BROWSER_PROFILE, IMPLEMENTATION
from provider.code_adapter import CodeAdapter, PROFILE as CODE_PROFILE
from provider.conversations import Conversations
from provider.db import Store
from provider.drafts import Drafts
from provider.harness_contract import CAPABILITIES, catalog
from provider.health_monitor import HealthMonitor
from provider.infra_configuration import catalog as infrastructure_catalog
from provider.infra_control import InfraControl
from provider.managed_contract import IMPLEMENTATIONS
from provider.mcp_remote_backend import RemoteConnection, RemoteMCPBackend
from provider.mcp_remote_bindings import BACKENDS
from provider.mcp_remote_contract import CONNECTION_ID
from provider.vm import VMAdapter
from provider.worker import Worker

SOURCE=b'''import json,pathlib,runpy,sys
context=json.load(sys.stdin);call=runpy.run_path('/workspace/capability_client.py')['call']
assert call('browser.acquire')['ok']
assert call('browser.navigate','https://example.com/')['ok']
page=call('browser.extract');assert page['ok'] and page['result']['status']==200
remote=call('mcp_remote.call','runtime_info',{'kind':'vm'});assert remote['ok'] and remote['result']['memory_mb']==768
assert call('code.acquire')['ok']
pathlib.Path('must-not-commit.json').write_text(json.dumps({'uncommitted':True}))
if context['input']['text']=='cancel-remote':
 result=call('mcp_remote.call','workspace_rules',{})
else:
 result=call('code.execute','import time;time.sleep(60)')
assert result['ok']
assert call('put','must_not_write',{'unexpected':True})['ok']
print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'Unexpected completion','result':{},'workspace_commit':{'files':['must-not-commit.json']}}))
'''
BUDGET={'cpu':4,'memory_mb':2112,'max_children':2}


def runtime(root,store):
    browser=PublishedBrowser(root);code=CodeAdapter(root)
    adapters={'container':DockerAdapter(),'vm':VMAdapter()}
    worker=Worker(store,adapters,managed_adapters={(IMPLEMENTATION,'container'):browser,('code-managed-v1','container'):code},
                  capability_adapters={('container','browser'):browser,('container','code'):code})
    return browser,code,adapters,worker


def configure(root,browser,code):
    import provider.infra_configuration as configuration
    original=infrastructure_catalog()
    profiles=[{'name':'fault-browser','version':'1',**BROWSER_PROFILE},{'name':'fault-code','version':'1',**CODE_PROFILE}]
    configuration.catalog=lambda:original|{'profiles':original['profiles']+profiles}
    for kind in ('browser','code_execution','mcp_remote'):CAPABILITIES[kind]=CAPABILITIES[kind]|{'state':'implemented'}
    CAPABILITIES['browser']=CAPABILITIES['browser']|{'implementation_id':IMPLEMENTATION}
    IMPLEMENTATIONS[IMPLEMENTATION]={'purpose':'browser','operations':['navigate','extract'],'adapter_sha256':browser.implementation_sha256,'policy_contract':'https-hosts-v1','profile_ref':BROWSER_PROFILE['profile_ref']}
    IMPLEMENTATIONS['code-managed-v1']={'purpose':'code','operations':['execute'],'adapter_sha256':code.implementation_sha256,'profile_ref':CODE_PROFILE['profile_ref']}
    config=json.loads((root/'fault-connection.json').read_text())
    BACKENDS[CONNECTION_ID]=RemoteMCPBackend(RemoteConnection(**config))
    return original['profiles'],profiles


def counts(store,browser,adapters):
    return {'unreleased_main':len(store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")),
            'unreleased_children':len(store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")),
            'managed_instances':sum(len(a.list_managed()) for a in adapters.values()),
            'private_networks':len(browser.client.networks.list(filters={'label':'agentone.component=private-network'}))}


def recover(root,store,browser,adapters,worker):
    before=counts(store,browser,adapters);worker.recover();after=counts(store,browser,adapters)
    if any(after.values()):raise RuntimeError('Fault candidate cleanup incomplete')
    report={'passed':True,'before':before,'after':after,'recovered_executions':len(store.query("SELECT id FROM infra_executions WHERE error='WORKER_RESTARTED'"))}
    (root/'combined-fault-recovery.json').write_text(json.dumps(report));return report


def main():
    parser=argparse.ArgumentParser();group=parser.add_mutually_exclusive_group();group.add_argument('--recover',action='store_true');group.add_argument('--execute',action='store_true');args=parser.parse_args()
    root=Path(os.environ['PROVIDER_DATA']);store=Store(root);store.init()
    browser,code,adapters,worker=runtime(root,store)
    if args.recover:recover(root,store,browser,adapters,worker);return
    if os.environ.get('PROVIDER_CPU_BUDGET')!='4':raise ValueError('Explicit candidate budget required')
    if args.execute:
        configure(root,browser,code)
        plan=json.loads((root/'fault-execution.json').read_text())
        execution=store.query('SELECT * FROM infra_executions WHERE id=?',(plan['execution_id'],))[0]
        lease=store.query('SELECT * FROM runtime_leases WHERE id=?',(plan['lease_id'],))[0]
        worker.run_one(execution,lease);return
    if Path('/run/secrets/model.json').exists():raise RuntimeError('Fault rehearsal must not mount model configuration')
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    token=secrets.token_urlsafe(24);pki=root/'remote-pki';metrics=root/'fault-remote-metrics.jsonl'
    url='https://127.0.0.1:'+str(port)+'/mcp'
    connection={'url':url,'token':token,'ca_pem':(pki/'ca.pem').read_text()}
    path=root/'fault-connection.json';path.write_text(json.dumps(connection));path.chmod(0o600)
    config={'mode':'timeout','token':token,'port':port,'metrics':str(metrics),'cert':str(pki/'server.pem'),'key':str(pki/'server.key')}
    log=(root/'fault-fixture.log').open('wb')
    fixture=subprocess.Popen(['/opt/mcp-venv/bin/python','-I','-B',str(Path(__file__).with_name('v03_remote_mcp_fixture.py'))],stdin=subprocess.PIPE,stdout=log,stderr=log)
    fixture.stdin.write((json.dumps(config)+'\n').encode());fixture.stdin.close()
    monitor=HealthMonitor(store);child=None;child_log=None
    try:
        until=time.monotonic()+10
        while time.monotonic()<until:
            if fixture.poll() is not None:raise RuntimeError('Fixture startup failed')
            try:
                with socket.create_connection(('127.0.0.1',port),timeout=.1):break
            except OSError:time.sleep(.05)
        else:raise TimeoutError('Fixture startup timed out')
        originals,profiles=configure(root,browser,code)
        owner='combined-faults-'+secrets.token_hex(4)
        store.seed_users({owner:{'role':'user','token':secrets.token_urlsafe(32),'grants':['register','publish','invoke','workspace_write','platform:manage','capability:browser','capability:code','capability:mcp_remote']}})
        infra=InfraControl(store)
        provider=infra.create_provider(owner,{'name':'Combination faults','adapter':'local-sandbox-v1','config_ref':'local-lab','runtime_kinds':['vm','container']},'provider')
        infra.provider_action(owner,provider['id'],{'action':'verify','expected_revision':0},'verify')
        templates={}
        for name,profile in [('container',originals[0]),('main',originals[2]),('browser',profiles[0]),('code_execution',profiles[1])]:
            t=infra.create_template(owner,provider['id'],profile,name)
            infra.template_action(owner,t['id'],{'action':'verify','expected_revision':0},'verify-'+name);templates[name]=t
        infra.provider_action(owner,provider['id'],{'action':'enable','expected_revision':1},'enable')
        c=catalog();ops={'workspace':['write_file'],'memory':['put'],'browser':['navigate','extract'],'code_execution':['execute'],'mcp_remote':['runtime_info','workspace_rules']}
        declaration={'harness_id':'byo-python-v2','protocol':'agentone-conversation-v2','dependency_profile':'stdlib-v1','catalog_sha256':c['catalog_sha256'],
                     'capabilities':[{'capability_id':k,'implementation_id':c['capabilities'][k]['implementation_id'],'operations':v} for k,v in ops.items()]}
        body={'name':'Combined faults','mode':'byo','source_b64':base64.b64encode(SOURCE).decode(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external','system':'',
              'policy':{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['put'],'mcp_tools':[],'model':False},
              'harness':{'template_id':templates['main']['id'],'declaration':declaration,'managed_templates':{k:templates[k]['id'] for k in ('browser','code_execution')},'browser_policy':{'allowed_hosts':['example.com']}}}
        drafts=Drafts(store);domain=Conversations(store);draft=drafts.create(owner,body,'draft');pub=drafts.release(owner,draft['id'],0,'publish','release')['publication']
        frozen=json.loads(store.query('SELECT binding_json FROM publication_harness WHERE publication_id=?',(pub['id'],))[0]['binding_json'])
        if frozen['managed']['budget']!=BUDGET:raise ValueError('Unexpected frozen budget')
        monitor.start();report={'scope':'real VM/Browser/code/TLS MCP fault combinations; no models','cases':{},'publication_budget':BUDGET}
        for mode in ('cancel-code','cancel-remote','crash-code'):
            conv=domain.create(owner,pub['id'],mode);turn=domain.submit(owner,conv['id'],{'expected_version':0,'expected_workspace_revision':0,'input':{'text':mode}},mode)
            execution,lease=store.admit()
            if execution['id']!=turn['execution_id']:raise RuntimeError('Unexpected fault execution')
            (root/'fault-execution.json').write_text(json.dumps({'execution_id':execution['id'],'lease_id':lease['id']}))
            child_log=(root/(mode+'-worker.log')).open('wb')
            child=subprocess.Popen([sys.executable,'-m','validation.v03_candidate_combined_faults','--execute'],stdout=child_log,stderr=child_log,start_new_session=True)
            until=time.monotonic()+100;observed=None
            while time.monotonic()<until:
                if child.poll() is not None:raise RuntimeError('Candidate ended before fault point')
                resources=store.query("SELECT * FROM capability_resource_leases WHERE execution_id=? AND state='READY' ORDER BY purpose",(execution['id'],))
                if [r['purpose'] for r in resources]==['browser','code']:
                    if mode=='cancel-remote':
                        events=[json.loads(line) for line in metrics.read_text().splitlines()] if metrics.exists() else []
                        ready=sum(e.get('tool')=='workspace_rules' for e in events)==1
                    else:
                        rows=store.query("SELECT status FROM managed_tool_calls WHERE execution_id=? AND op='code.execute'",(execution['id'],))
                        ready=False
                        if rows==[{'status':'PENDING'}] and code.path(resources[1],'.intent').exists():
                            target=code.owned(resources[1])
                            if target is not None:
                                # Read only cmdlines inside this owned child; Docker top depends on host ps options.
                                probe=target.exec_run(['python3','-I','-B','-c',"import pathlib,json;needle=b'time.'+b'sleep(60)';found=False\nfor p in pathlib.Path('/proc').glob('[0-9]*/cmdline'):\n try:found=found or needle in p.read_bytes()\n except OSError:pass\nprint(json.dumps(found))"])
                                ready=probe.exit_code==0 and json.loads(probe.output) is True
                    if ready:observed=counts(store,browser,adapters);break
                time.sleep(.05)
            if observed is None:raise TimeoutError('Fault point not reached')
            if observed!={'unreleased_main':1,'unreleased_children':2,'managed_instances':4,'private_networks':1}:raise ValueError('Real combined resources missing')
            if mode=='crash-code':
                os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=10)
                if child.returncode!=-signal.SIGKILL:raise RuntimeError('Hard interruption not confirmed')
                left=counts(store,browser,adapters)
                if left!=observed:raise ValueError('Crash did not leave real resources')
                child_log.close();child_log=None
                with (root/'crash-fresh-recovery.log').open('wb') as recovery_log:
                    subprocess.run([sys.executable,'-m','validation.v03_candidate_combined_faults','--recover'],stdout=recovery_log,stderr=recovery_log,check=True,timeout=90)
                recovery=json.loads((root/'combined-fault-recovery.json').read_text())
                if recovery['before']!=observed or recovery['recovered_executions']!=1:raise ValueError('Fresh process recovery did not observe crash resources')
            else:
                store.cancel(execution['id']);child.wait(timeout=60)
                if child.returncode!=0:raise RuntimeError('Canceled Worker did not settle')
                child_log.close();child_log=None;recovery=None
            child=None
            state=store.query('SELECT state,error FROM infra_executions WHERE id=?',(execution['id'],))[0]
            if state['state']!=('FAILED' if mode=='crash-code' else 'CANCELED'):raise ValueError('Unexpected fault state')
            if mode=='crash-code' and state['error']!='WORKER_RESTARTED':raise ValueError('Restart failure reason missing')
            files=AgentDomain(store).get_workspace(owner,conv['workspace_id'])['files']
            if files or store.query('SELECT key FROM memory_documents WHERE namespace_id=?',(conv['memory_id'],)) or store.query('SELECT execution_id FROM conversation_results WHERE execution_id=?',(execution['id'],)):raise ValueError('Fault task committed state')
            if store.query('SELECT seq FROM capability_calls WHERE execution_id=?',(execution['id'],)):raise ValueError('Memory dispatched after fault')
            resources=store.query('SELECT purpose,state FROM capability_resource_leases WHERE execution_id=? ORDER BY purpose',(execution['id'],))
            if resources!=[{'purpose':'browser','state':'RELEASED'},{'purpose':'code','state':'RELEASED'}]:raise ValueError('Children not released')
            receipt=(store.query("SELECT status FROM external_calls WHERE execution_id=? AND kind='mcp_remote' ORDER BY seq",(execution['id'],))[-1] if mode=='cancel-remote' else store.query("SELECT status FROM managed_tool_calls WHERE execution_id=? AND op='code.execute'",(execution['id'],))[0])
            expected='PENDING' if mode in ('crash-code','cancel-remote') else 'UNKNOWN'
            if receipt['status']!=expected:raise ValueError('Unknown receipt not preserved')
            value=counts(store,browser,adapters)
            if any(value.values()):raise RuntimeError('Fault resources remain')
            report['cases'][mode]={'state':state['state'],'error':state['error'],'observed_before_fault':observed,'actual_code_running':mode!='cancel-remote','remote_dispatched_before_cancel':mode=='cancel-remote','unknown_receipt_status':receipt['status'],'memory_calls':0,'workspace_committed':False,'conversation_result_committed':False,'released_children':resources,'fresh_process_recovery':recovery,**value}
        events=[json.loads(line) for line in metrics.read_text().splitlines()]
        dispatches={'runtime_info':sum(e.get('tool')=='runtime_info' for e in events),'workspace_rules':sum(e.get('tool')=='workspace_rules' for e in events)}
        if dispatches!={'runtime_info':3,'workspace_rules':1}:raise ValueError('Remote fault tool unexpectedly retried')
        if store.query("SELECT seq FROM external_calls WHERE kind='model'"):raise ValueError('Model call in no-model fault run')
        for table,column in [('publication_harness','binding_json'),('infra_executions','request_json'),('events','detail'),('external_calls','response_json')]:
            data=json.dumps(store.query('SELECT '+column+' FROM '+table))
            if token in data or url in data:raise ValueError('Connection material exposed')
        report.update(passed=True,remote_tool_dispatches=dispatches,model_calls=0,no_model_configuration_mounted=True,connection_credentials_not_exposed=True)
        (root/'combined-fault-result.json').write_text(json.dumps(report,indent=2)+'\n')
    finally:
        if child is not None and child.poll() is None:os.killpg(child.pid,signal.SIGKILL);child.wait(timeout=10)
        if child_log is not None:child_log.close()
        monitor.stop();fixture.kill();fixture.wait(timeout=5);log.close()


if __name__=='__main__':main()
