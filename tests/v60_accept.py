#!/usr/bin/env python3
"""v60 synthetic API and resident-runtime acceptance, run inside an API Pod.

Reuse this run's private v59 fixture. Credentials never leave the process/Pod;
public evidence contains only synthetic resource IDs and check names. Existing
customer resources and external MCP endpoints are not invoked.
"""
import argparse,json,pathlib,time,urllib.request,urllib.error,uuid

SOURCE = '''def execute(context, call):
    import json, os, urllib.request
    def invoke(code, ordinal):
        req = urllib.request.Request(os.environ['AGENTONE_DATA_URL'].rstrip('/') + '/api/runtime/tools/code/execute',
            data=json.dumps({'code':code,'invocation':{'step':1,'ordinal':ordinal}}).encode(),
            headers={'Authorization':'Bearer '+os.environ['AGENTONE_DATA_TOKEN'],'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=180) as response:
            return json.load(response)
    code="counter = globals().get('counter',0)+1; print('counter='+str(counter))"
    first=invoke(code,1)
    duplicate=invoke(code,1)
    observed=invoke("print('counter='+str(counter))",2)
    if first.get('state')!='SUCCEEDED' or first.get('stdout')!=duplicate.get('stdout') or first.get('stdout')!=observed.get('stdout'):
        raise RuntimeError('resident invocation reuse or deduplication failed')
    old=call('memory.get',scope='long_term',key='v60-validation').get('item')
    call('memory.put',scope='long_term',key='v60-validation',value='synthetic-only',expected_revision=old.get('revision') if old else None)
    return {'assistant_message':'V60-CODE-CHECK:'+first['stdout'].strip(),'result':{'resident_reuse':True,'deduplicated':True}}
'''


def main():
    p=argparse.ArgumentParser();p.add_argument('--fixture',required=True);p.add_argument('--evidence',required=True);a=p.parse_args()
    fixture=pathlib.Path(a.fixture);d=json.loads(fixture.read_text());token=d['token'];base='http://127.0.0.1:8080'
    checks=[];resources={}
    def save():
        fixture.write_text(json.dumps(d,indent=2));fixture.chmod(0o600)
        pathlib.Path(a.evidence).write_text(json.dumps({'checks':checks,'resources':resources,'passed':False},indent=2))
    def req(path,body=None,method=None,expected=(200,201)):
        request=urllib.request.Request(base+path,data=json.dumps(body).encode() if body is not None else None,
            method=method,headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
        try:
            with urllib.request.urlopen(request,timeout=90) as r:status,value=r.status,json.load(r)
        except urllib.error.HTTPError as e:status,value=e.code,json.loads(e.read())
        if status not in expected:raise RuntimeError('unexpected HTTP '+str(status)+' at '+path+': '+str(value.get('error',''))[:180])
        return value
    def check(name):checks.append(name);save();print('PASS '+name,flush=True)
    templates=req('/api/sandbox-templates')['items'];assert len(templates)>=2 and all(t['capacity_applied'] is False and t['execution_enabled'] for t in templates)
    req('/api/sandbox-templates/builtin-code-sandbox/capacity',{'expected_revision':1,'capacity_policy':{'min_idle':1,'max_instances':2,'prewarm_enabled':True}},expected=(403,))
    check('template definitions visible; capacity not applied; non-admin mutation rejected')
    suffix=uuid.uuid4().hex[:8]
    memory=req('/api/memory-instances',{'name':'v60-memory-'+suffix,'engine':'explicit'})['id'];resources['memory_instance_id']=memory
    custom=req('/api/tools',{'name':'v60-tool-'+suffix,'description':'synthetic definition only'})['id'];resources['tool_id']=custom
    cv=req('/api/tools/'+custom+'/versions',{'execution_mode':'managed','tool_kind':'custom','sandbox_template_version_id':'builtin-code-sandbox-v1'})
    assert cv['sandbox_template_version_id']=='builtin-code-sandbox-v1'
    aid=req('/api/agents',{'name':'v60-tools-'+suffix,'runtime_kind':'container'})['id'];d['agents'].append(aid);save()
    req('/api/agents/'+aid+'/draft',{'mode':'byo','runtime_kind':'container','source':SOURCE,'capabilities':{
        'memory':{'session':True,'long_term':True},'tool_version_ids':[cv['id']],'tools':{'code':True}}})
    draft=req('/api/agents/'+aid+'/draft')['draft'];assert draft['capabilities']['tools']['code']
    ver=req('/api/agents/'+aid+'/versions',{})['id'];pub=req('/api/agents/'+aid+'/publications',{'version_id':ver})['id']
    dep=req('/api/agents/'+aid+'/deployments',{'publication_id':pub,'name':'v60-test-'+suffix,'memory_instance_id':memory})['id'];resources['deployment_id']=dep
    sid=req('/api/deployments/'+dep+'/sessions',{})['id'];d['sessions'].append(sid);resources['session_id']=sid;save()
    for count in (1,2):
        turn=req('/api/sessions/'+sid+'/turns',{'input':'v60-validation'})['id'];d['turns'].append(turn);save()
        deadline=time.monotonic()+240
        while time.monotonic()<deadline:
            item=req('/api/turns/'+turn)
            if item['state'] in ('SUCCEEDED','FAILED','CANCELLED'):break
            time.sleep(1)
        assert item['state']=='SUCCEEDED',str(item.get('error',''))[:200]
        assert 'counter='+str(count) in item.get('assistant_message','')
        deadline=time.monotonic()+60
        while time.monotonic()<deadline:
            evidence=req('/api/turns/'+turn+'/evidence')
            if evidence['resource'].get('release_state') in ('RELEASED','NONE'):break
            time.sleep(1)
        assert evidence['resource'].get('release_state') in ('RELEASED','NONE')
        check('resident Code reuse and invocation dedupe across Turn '+str(count)+'; Agent runtime released')
    sessions=req('/api/tool-sessions?agent_session_id='+sid)['items'];assert len(sessions)==1;ts=sessions[0];resources['tool_session_id']=ts['id']
    from agentone import config
    from provider.task_ledger import Ledger
    with Ledger(config.DB_DSN)._tx() as con:
        row=con.run('SELECT sandbox_template_version_id,runtime_ref FROM tool_sessions WHERE id=:i AND owner_id=:o',i=ts['id'],o=d['owner_id'])[0]
    assert row[0]=='builtin-code-sandbox-v1';resources['tool_runtime_ref']=row[1]
    inv=req('/api/tool-sessions/'+ts['id']+'/invocations')['items'];assert len(inv)==4 and all(x['state']=='SUCCEEDED' for x in inv)
    check('resident Tool Session pinned to template; four unique invocation records')
    impact=req('/api/components/memory-instances/'+memory+'/impact');assert not impact['can_delete']
    req('/api/components/memory-instances/'+memory+'/lifecycle',{'action':'offline','expected_state':'ACTIVE'})
    req('/api/components/memory-instances/'+memory+'/lifecycle',{'action':'delete','expected_state':'OFFLINE'},expected=(409,))
    req('/api/components/tools/'+custom+'/lifecycle',{'action':'offline','expected_state':'ACTIVE'})
    req('/api/components/tools/'+custom+'/lifecycle',{'action':'delete','expected_state':'OFFLINE'},expected=(409,))
    check('component impact, historical/data deletion guard and normal offline')
    req('/api/sessions/'+sid+'/close',{})
    assert all(s['state']=='CLOSED' for s in req('/api/tool-sessions?agent_session_id='+sid)['items'])
    from agentone import tool_runtime
    core=tool_runtime._client();deadline=time.monotonic()+60;gone=False
    while time.monotonic()<deadline:
        try:core.read_namespaced_pod(row[1],config.RUNTIME_NAMESPACE)
        except Exception as exc:
            if getattr(exc,'status',None)==404:gone=True;break
            raise
        time.sleep(1)
    assert gone
    check('closing Agent Session closed Tool Session and removed its runtime')
    pathlib.Path(a.evidence).write_text(json.dumps({'checks':checks,'resources':resources,'passed':True},indent=2))

if __name__=='__main__':main()
