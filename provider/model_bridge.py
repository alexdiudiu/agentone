"""Fixed HTTPS endpoint, no redirects, no credential/error-body logging."""
import json,resource,sys
from pathlib import Path
from urllib.request import Request,build_opener,ProxyHandler,HTTPRedirectHandler

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

resource.setrlimit(resource.RLIMIT_FSIZE,(65536,65536))
config=json.loads(Path('/run/secrets/model.json').read_text())
assert config['base_url']=='https://api.deepseek.com/anthropic'
request=json.loads(sys.stdin.buffer.read(4097))
body={'model':config['model'],'max_tokens':512,'thinking':{'type':'disabled'},'messages':request['messages']}
if request.get('system'):body['system']=request['system']
if request['tools']:body['tools']=request['tools']
req=Request(config['base_url']+'/v1/messages',data=json.dumps(body).encode(),headers={'Content-Type':'application/json','x-api-key':config['token'],'anthropic-version':'2023-06-01'},method='POST')
try:
    with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=30) as response:raw=response.read(16001)
    assert len(raw)<=16000
    data=json.loads(raw)
    assert isinstance(data['content'],list) and data.get('type')=='message'
    result={'content':data['content'],'stop_reason':data.get('stop_reason'),'model':data['model'],'usage':{k:v for k,v in data.get('usage',{}).items() if isinstance(v,(int,float))},'real_model_call':True}
    text=json.dumps(result,ensure_ascii=False,separators=(',',':'))
    assert len(text.encode())<=3800
    print(text)
except Exception:
    raise SystemExit(1)
