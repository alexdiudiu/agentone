#!/usr/bin/env python3
"""Live v59 synthetic acceptance. Run inside an API Pod; secrets stay private.

Requires --fixture (0600 on the node/Pod). Never print the fixture: it contains
only the newly created test user's token, not any provider key. --cleanup closes
and offlines only the recorded synthetic resources. Evidence contains no tokens.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import time
import urllib.error
import urllib.request


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--fixture',required=True)
    parser.add_argument('--evidence',required=True)
    parser.add_argument('--environment',choices=['preview','production'],required=True)
    parser.add_argument('--cleanup',action='store_true')
    parser.add_argument('--verify-routing',action='store_true')
    args=parser.parse_args()
    os.umask(0o077)
    base='http://127.0.0.1:8080'
    fixture=Path(args.fixture)
    data=json.loads(fixture.read_text()) if args.cleanup or args.verify_routing else {'sessions':[],'agents':[],'models':[],'turns':[],'checks':[],'environment':args.environment}
    def save():fixture.write_text(json.dumps(data,indent=2));fixture.chmod(0o600)
    def request(path,body=None,token=None,expected=(200,201)):
        token=token or data.get('token') or os.environ['AGENTONE_ADMIN_TOKEN']
        req=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,
            headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(req,timeout=60) as response: status=response.status; result=json.load(response)
        except urllib.error.HTTPError as exc:
            status=exc.code
            result=json.loads(exc.read())
        if status not in expected:
            # No request body, token, or provider response is printed.
            raise RuntimeError('unexpected HTTP %s at %s: %s'%(status,path,str(result.get('error',''))[:250]))
        return result
    def check(name):data['checks'].append(name);save();print('PASS',name,flush=True)
    def turn(sid,label,expected_marker=None):
        created=request('/api/sessions/'+sid+'/turns',{'input':'请回复验收标记'})
        data['turns'].append(created['id']);save()
        until=time.monotonic()+240
        while time.monotonic()<until:
            item=request('/api/turns/'+created['id'])
            if item['state'] in ('SUCCEEDED','FAILED','CANCELLED'):break
            time.sleep(1)
        assert item['state']=='SUCCEEDED',(label,item.get('error'))
        if expected_marker:
            assert expected_marker in str(item.get('assistant_message') or ''),(label,'unexpected reply')
        evidence=request('/api/turns/'+created['id']+'/evidence')
        assert evidence['service_revision_id'] and evidence['session_id']==sid
        assert evidence['execution']['model_calls']>0
        until=time.monotonic()+60
        while evidence['resource'].get('release_state') not in ('RELEASED','NONE') and time.monotonic()<until:
            time.sleep(1);evidence=request('/api/turns/'+created['id']+'/evidence')
        assert evidence['resource'].get('release_state') in ('RELEASED','NONE')
        check(label+' real model and execution evidence; runtime released')
        return created['id']
    if args.verify_routing:
        for key in ('candidate_turn_id','online_turn_id'):
            item=request('/api/turns/'+data[key])
            assert 'V59_V2' in str(item.get('assistant_message') or '')
        turn(data['sessions'][0],'existing session after rollback','V59_V1')
        fresh=request('/api/deployments/'+data['deployment_id']+'/sessions',{})['id']
        data['sessions'].append(fresh);save()
        turn(fresh,'new session after rollback','V59_V1')
        failed_agent=request('/api/agents',{'name':'v59失败归因验收','runtime_kind':'container'})['id']
        data['agents'].append(failed_agent);save()
        request('/api/agents/'+failed_agent+'/draft',{'mode':'byo','runtime_kind':'container',
            'source':"def execute(context, call):\n    raise RuntimeError('agent failed validation probe')\n",'capabilities':{}})
        failed_version=request('/api/agents/'+failed_agent+'/versions',{})['id']
        failed_pub=request('/api/agents/'+failed_agent+'/publications',{'version_id':failed_version})['id']
        failed_dep=request('/api/agents/'+failed_agent+'/deployments',{'publication_id':failed_pub,'name':'v59失败归因合成服务'})['id']
        failed_session=request('/api/deployments/'+failed_dep+'/sessions',{})['id']
        data['sessions'].append(failed_session);save()
        failed_turn=request('/api/sessions/'+failed_session+'/turns',{'input':'触发受控异常'})['id']
        data['turns'].append(failed_turn);data['failure_turn_id']=failed_turn;save()
        until=time.monotonic()+180
        while time.monotonic()<until:
            item=request('/api/turns/'+failed_turn)
            if item['state'] in ('SUCCEEDED','FAILED','CANCELLED'):break
            time.sleep(1)
        assert item['state']=='FAILED','controlled BYO exception must fail'
        failure=request('/api/turns/'+failed_turn+'/evidence')
        assert failure['failure']['source']=='AGENT',failure['failure']
        until=time.monotonic()+60
        while failure['resource'].get('release_state') not in ('RELEASED','NONE') and time.monotonic()<until:
            time.sleep(1);failure=request('/api/turns/'+failed_turn+'/evidence')
        assert failure['resource'].get('release_state') in ('RELEASED','NONE')
        check('controlled real BYO failure attributed to Agent; runtime released')
        Path(args.evidence).write_text(json.dumps({k:v for k,v in data.items() if k!='token'},indent=2))
        return
    if args.cleanup:
        for sid in data['sessions']:request('/api/sessions/'+sid+'/close',{},expected=(200,404))
        deployments={request('/api/sessions/'+sid)['deployment_id'] for sid in data['sessions']}
        for deployment in deployments:
            request('/api/deployments/'+deployment+'/lifecycle',{'action':'offline'})
            request('/api/deployments/'+deployment+'/lifecycle',{'action':'delete'})
        for aid in data['agents']:request('/api/agents/'+aid+'/lifecycle',{'action':'offline'})
        # Model credentials may be cleared only after bindings and sessions are inactive.
        for model in data['models']:
            req=urllib.request.Request(base+'/api/model-connections/'+model,method='DELETE',headers={'Authorization':'Bearer '+data['token']})
            try:
                with urllib.request.urlopen(req,timeout=30) as response:response.read()
            except urllib.error.HTTPError as exc:
                raise RuntimeError('synthetic model cleanup rejected: HTTP '+str(exc.code))
        from agentone import config
        from provider.task_ledger import Ledger
        with Ledger(config.DB_DSN)._tx() as con:
            con.run('UPDATE platform_users SET token_hash=:h WHERE id=:i',h=secrets.token_hex(32),i=data['owner_id'])
        data.pop('token',None)
        data['cleaned']=True;save()
        public={k:v for k,v in data.items() if k!='token'}
        Path(args.evidence).write_text(json.dumps(public,indent=2));print('PASS synthetic resources closed/offline; model keys cleared',flush=True)
        return
    assert not fixture.exists(),'use a new fixture filename; do not overwrite an existing test account'
    uid=request('/api/admin/users',{'username':'v59-'+args.environment+'-'+secrets.token_hex(4),'role':'user'})
    data['token']=uid['token'];data['owner_id']=uid['id'];save()
    from agentone import config
    for label in ('online','test'):
        model=request('/api/model-connections',{'name':'v59-'+label,'provider':config.MODEL_PROVIDER,
            'base_url':config.MODEL_BASE_URL,'model':config.MODEL_NAME,'api_key':config.MODEL_KEY})
        data['models'].append(model['id']);save()
    aid=request('/api/agents',{'name':'v59发布验收','runtime_kind':'container'})['id'];data['agents'].append(aid);save()
    def version(label):
        request('/api/agents/'+aid+'/draft',{'mode':'configured','runtime_kind':'container',
            'system_prompt':'你是验收助手。只回复 '+label+'，不要调用工具。','model_connection_id':data['models'][0],
            'capabilities':{'memory':{'session':True},'tools':{'code':False,'browser':False}}})
        return request('/api/agents/'+aid+'/versions',{})['id']
    v1=version('V59_V1');pub1=request('/api/agents/'+aid+'/publications',{'version_id':v1})['id']
    dep=request('/api/agents/'+aid+'/deployments',{'publication_id':pub1,'name':'v59合成服务','model_connection_id':data['models'][0]})['id']
    data['deployment_id']=dep;data['v1']=v1;save()
    old=request('/api/deployments/'+dep+'/sessions',{})['id'];data['sessions'].append(old);save()
    request('/api/sessions/'+old+'/files',{'name':'online-only.txt','content_b64':base64.b64encode(b'production-synthetic-marker').decode()})
    v2=version('V59_V2');data['v2']=v2;save()
    candidate=request('/api/deployments/'+dep+'/candidate',{'source_version_id':v2,'model_connection_id':data['models'][1],'expected_revision':0})
    debug=request('/api/deployments/'+dep+'/candidate/debug',{})
    data['agents'].append(candidate['shadow_agent_id']);data['sessions'].append(debug['session_id']);save()
    assert request('/api/sessions/'+debug['session_id'])['agent_id']!=aid
    assert not request('/api/sessions/'+debug['session_id']+'/files')['items']
    assert request('/api/deployments/'+dep)['active_version_id']==v1
    check('candidate identity/files isolated; online version unchanged')
    data['candidate_turn_id']=turn(debug['session_id'],'candidate','V59_V2')
    report=request('/api/deployments/'+dep+'/validate',{'version_id':v2})
    assert report['allowed'] and report['diff']
    blocked=request('/api/deployments/'+dep+'/validate',{'version_id':v2,'model_connection_id':'missing-model'})
    assert not blocked['allowed']
    assert request('/api/deployments/'+dep)['generation']==1
    check('preflight dependencies reject invalid model; configuration diff available')
    result=request('/api/deployments/'+dep+'/candidate/promote',{'expected_revision':candidate['revision'],'expected_generation':1})
    assert result['version_id']==v2 and result['model_connection_id']==data['models'][0]
    assert request('/api/sessions/'+old)['version_id']==v1
    fresh=request('/api/deployments/'+dep+'/sessions',{})['id'];data['sessions'].append(fresh);save()
    assert request('/api/sessions/'+fresh)['version_id']==v2
    data['online_turn_id']=turn(fresh,'promoted version','V59_V2')
    rolled=request('/api/deployments/'+dep+'/rollback',{'expected_generation':2,'reason':'v59 synthetic acceptance rollback'})
    assert rolled['action']=='ROLLBACK' and rolled['generation']==3 and rolled['version_id']==v1
    assert request('/api/sessions/'+fresh)['version_id']==v2
    check('promotion/rollback create new revisions; existing sessions remain pinned')
    tickets=request('/api/deployments/'+dep+'/releases')['items']
    assert len(tickets)==2 and all(t['state']=='SUCCEEDED' for t in tickets)
    # Exercise failure attribution without injecting or altering any running task.
    failed=request('/api/sessions/'+old+'/turns',{'input':''},expected=(400,))
    assert failed.get('error')
    check('input rejection and release history visible')
    data['passed']=True;save()
    Path(args.evidence).write_text(json.dumps({k:v for k,v in data.items() if k!='token'},indent=2))
    print('PASS v59 '+args.environment+' live flow; synthetic fixture ready for desktop browser',flush=True)


if __name__=='__main__':main()
