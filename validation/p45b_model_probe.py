"""Operator-only config validation; never prints token or provider error body."""
import json,os
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler
from urllib.error import HTTPError
p=Path('/etc/agent-one-lab/model.json');config=json.loads(p.read_text());records=[]
for model in [config['requested_model'],config['requested_model'].removesuffix('[1m]')]:
    req=Request(config['base_url']+'/v1/messages',data=json.dumps({'model':model,'max_tokens':16,'thinking':{'type':'disabled'},'messages':[{'role':'user','content':'Reply only OK.'}]}).encode(),headers={'x-api-key':config['token'],'anthropic-version':'2023-06-01','Content-Type':'application/json'})
    try:
        with build_opener(ProxyHandler({})).open(req,timeout=30) as r:data=json.loads(r.read(16000))
        records.append({'requested_model':model,'http_status':200,'actual_model':data['model'],'usage':data.get('usage',{})})
        config['model']=model;p.write_text(json.dumps(config));os.chmod(p,0o440)
        break
    except HTTPError as e:
        records.append({'requested_model':model,'http_status':e.code})
        if e.code!=400:raise SystemExit('Model probe failed; see sanitized status')
else:raise SystemExit('No accepted model name')
Path('/opt/agent-one-lab/evidence/p45b2/model-probe.json').write_text(json.dumps({'passed':True,'probes':records},indent=2)+'\n')
print('MODEL_PROBE_PASS',records[-1]['actual_model'])
