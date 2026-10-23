"""Operator-reviewed, bounded stdlib fixture; input selects fixed test modes only."""
import json,os,pathlib,runpy,socket,sys,time
context=json.load(sys.stdin);params=context['input'];mode=params.get('mode','ok')
assert mode in ('ok','hold','fail')
call=runpy.run_path('/workspace/capability_client.py')['call']
previous=call('get','container-probe');assert previous['ok'],previous
work=pathlib.Path(context['workspace']['path']);state=work/'probe.json'
prior=json.loads(state.read_text()) if state.exists() else {'runs':0}
if mode=='hold':time.sleep(30)
if mode=='fail':
 state.write_text('{"not_committed":true}')
 raise RuntimeError('CONTROLLED_AGENT_FAILURE')
status={x.split(':',1)[0]:x.split(':',1)[1].strip() for x in pathlib.Path('/proc/self/status').read_text().splitlines() if ':' in x}
connection=socket.socket();connection.settimeout(.3)
try:connection.connect(('192.168.12.215',18180));blocked=False
except OSError:blocked=True
finally:connection.close()
assert os.getuid()!=0 and status['CapEff']=='0000000000000000' and status['NoNewPrivs']=='1' and blocked
secrets_present={p:pathlib.Path(p).exists() for p in ('/run/secrets/model.json','/run/secrets/users.json','/var/run/docker.sock','/run/container-trust/catalog.json')}
assert not any(secrets_present.values())
runs=prior['runs']+1;response=call('put','container-probe',{'runs':runs});assert response['ok'],response
state.write_text(json.dumps({'runs':runs}))
print(json.dumps({'protocol':'agentone-python-v1','result':{'runs':runs,'previous_memory':previous['value'],'uid':os.getuid(),'cap_eff':status['CapEff'],'no_new_privileges':status['NoNewPrivs'],'network_denied':blocked,'secret_paths_present':secrets_present},'workspace_commit':{'files':['probe.json']}}))
