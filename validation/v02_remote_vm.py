"""Inside an isolated candidate container on the server. Real small VM, no model."""
import base64
import hashlib
import json
import secrets
import time
from pathlib import Path

from provider.agent_domain import AgentDomain
from provider.conversations import Conversations
from provider.db import Store
from provider.vm import VMAdapter
from provider.worker import Worker


def main():
    store=Store();store.init()
    # A fresh isolated data mount is mandatory. Never seed or reset production.
    if store.query('SELECT count(*) n FROM users')[0]['n']:
        raise RuntimeError('Fresh rehearsal data required')
    owner='v2-c1-check'
    store.seed_users({owner:{'role':'user','token':secrets.token_urlsafe(40),'grants':['register','publish','invoke','workspace_write']}})
    domain=Conversations(store);adapter=VMAdapter();worker=Worker(store,{'vm':adapter})
    before=adapter.list_managed()
    if before:raise RuntimeError('VM broker must be idle for this rehearsal')
    source=Path('/app/examples/conversation_csv/agent.py').read_bytes()
    agent=domain.register(owner,{'name':'CSV conversation reference','source_b64':base64.b64encode(source).decode(),
        'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'code'},'register')
    publication=domain.publish(owner,agent['id'],{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':[],'mcp_tools':[],'model':False},'','publish')
    conversation=domain.create(owner,publication['id'],'conversation')
    checks=[];started=time.monotonic()
    def run(conv,index,total,question,expected_previous,expected_history):
        view=domain.get(owner,conv['id']);workspace=AgentDomain(store).get_workspace(owner,conv['workspace_id'])
        domain.upload_csv(owner,conv['id'],{'expected_version':view['version'],'expected_workspace_revision':workspace['revision'],
            'csv_text':'amount\n'+str(total)+'\n'},'csv-'+str(index))
        workspace=AgentDomain(store).get_workspace(owner,conv['workspace_id'])
        payload={'expected_version':view['version'],'expected_workspace_revision':workspace['revision'],'input':{'text':question}}
        turn=domain.submit(owner,conv['id'],payload,'turn-'+str(index))
        assert domain.submit(owner,conv['id'],payload,'turn-'+str(index))['execution_id']==turn['execution_id']
        context=json.loads(store.query('SELECT context_json FROM conversation_turns WHERE id=?',(turn['id'],))[0]['context_json'])
        assert len(context['history'])==expected_history
        assert context['checkpoint']==(None if expected_previous is None else {'last_total':str(expected_previous)})
        worker.tick()
        value=domain.get(owner,conv['id'])
        assert value['turns'][-1]['state']=='SUCCEEDED'
        receipt=json.loads(store.query('SELECT output_json FROM conversation_results WHERE execution_id=?',(turn['execution_id'],))[0]['output_json'])
        assert receipt['result']['total']==str(total)
        if expected_previous is not None:
            assert '变化：'+str(total-expected_previous) in receipt['assistant_message']
            assert context['history'][0]['content']['text'] in receipt['assistant_message']
        files=AgentDomain(store).get_workspace(owner,conv['workspace_id'])['files']
        assert base64.b64decode(files['data.csv'])==('amount\n'+str(total)+'\n').encode()
        report=base64.b64decode(files['report.md'])
        assert str(total) in report.decode()
        evidence=store.query("SELECT detail FROM events WHERE execution_id=? AND kind='BACKEND_EVIDENCE'",(turn['execution_id'],))
        backend=json.loads(evidence[0]['detail'])
        assert backend['cpu']==1 and backend['configured_memory_mb']==768
        assert [x[1] for x in backend['interfaces']]==['lo']
        assert store.query("SELECT count(*) n FROM runtime_leases WHERE state!='RELEASED'")[0]['n']==0
        checks.append({'turn':index,'execution_id':turn['execution_id'],'history_messages':expected_history,'total':total,
                       'report_sha256':hashlib.sha256(report).hexdigest(),'runtime':'vm','cpu':1,'memory_mb':768})
    try:
        run(conversation,1,450,'统计金额并保存报告',None,0)
        run(conversation,2,600,'比较本轮与上轮金额',450,2)
        run(conversation,3,500,'继续比较，并引用最初请求',600,4)
        other=domain.create(owner,publication['id'],'independent')
        assert other['workspace_id']!=conversation['workspace_id']
        run(other,4,900,'独立会话首次统计',None,0)
        # Exercise the >40KB path with actual prior guest results, not injected history.
        large_source = b"import sys,json;raw=sys.stdin.buffer.read();context=json.loads(raw);print(json.dumps({'protocol':'agentone-conversation-v2','assistant_message':'a'*8192,'result':{'guest_context_bytes':len(raw)},'checkpoint':{'padding':'c'*7500}}))"
        large_agent=domain.register(owner,{'name':'Large context wire check','source_b64':base64.b64encode(large_source).decode(),
            'sha256':hashlib.sha256(large_source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external'},'large-register')
        large_pub=domain.publish(owner,large_agent['id'],{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':[],'mcp_tools':[],'model':False},'s'*4096,'large-publish')
        large_conv=domain.create(owner,large_pub['id'],'large-conversation');large_checks=[]
        for index in range(3):
            view=domain.get(owner,large_conv['id'])
            turn=domain.submit(owner,large_conv['id'],{'expected_version':view['version'],'expected_workspace_revision':0,'input':{'text':'u'*4096}},'large-'+str(index))
            frozen=json.loads(store.query('SELECT context_json FROM conversation_turns WHERE id=?',(turn['id'],))[0]['context_json'])
            expected_bytes=len(json.dumps(frozen,ensure_ascii=False,separators=(',',':')).encode())
            worker.tick()
            assert domain.get(owner,large_conv['id'])['turns'][-1]['state']=='SUCCEEDED'
            result=json.loads(store.query('SELECT output_json FROM conversation_results WHERE execution_id=?',(turn['execution_id'],))[0]['output_json'])
            assert result['result']['guest_context_bytes']==expected_bytes
            large_checks.append({'execution_id':turn['execution_id'],'guest_context_bytes':expected_bytes})
        assert large_checks[-1]['guest_context_bytes']>40000
        assert adapter.list_managed()==[]
        report={'passed':True,'scope':'real VM + v2 guest Runner + isolated Store; deterministic reference Agent, no model/BFF/UI',
                'checks':checks,'large_context_checks':large_checks,'elapsed_seconds':round(time.monotonic()-started,2),'schema':store.query('SELECT max(version) n FROM schema_version')[0]['n'],
                'real_model_calls':0,'production_data_modified':False,'managed_vms_after':0}
        (store.root/'v22c1-vm.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    finally:
        worker.recover()
        assert store.query("SELECT count(*) n FROM runtime_leases WHERE state!='RELEASED'")[0]['n']==0
        assert adapter.list_managed()==[]

if __name__=='__main__':main()
