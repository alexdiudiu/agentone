"""V2 fixed HTTPS bridge. Never prints configuration or supplier response bodies."""
import json
from pathlib import Path
import resource
import runpy
import sys
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

resource.setrlimit(resource.RLIMIT_FSIZE,(262144,262144))
contract=runpy.run_path(str(Path(__file__).with_name('model_protocol_v2.py')))
try:
    config=json.loads(Path('/run/secrets/model.json').read_text())
    if config['base_url']!='https://api.deepseek.com/anthropic':raise ValueError()
    request=contract['validate'](contract['decode'](sys.stdin.buffer.read(65537),65536))
    body={'model':config['model'],'max_tokens':2048,'thinking':{'type':'disabled'},'messages':request['messages']}
    if request.get('system'):body['system']=request['system']
    if request['tools']:body['tools']=request['tools']
    # The actual supplier envelope must also fit, after adding model parameters.
    raw=contract['encode'](body,65536)
    req=Request(config['base_url']+'/v1/messages',data=raw,headers={'Content-Type':'application/json','x-api-key':config['token'],'anthropic-version':'2023-06-01'},method='POST')
    with build_opener(ProxyHandler({}),NoRedirect()).open(req,timeout=30) as response:
        raw=response.read(65537)
    data=contract['decode'](raw,65536)
    result=contract['normalize'](data,[tool['name'] for tool in request['tools']])
    sys.stdout.buffer.write(contract['encode'](result,15000))
except HTTPError as error:
    print('MODEL_HTTP_'+str(error.code),file=sys.stderr);raise SystemExit(1)
except (URLError,TimeoutError):
    print('MODEL_NETWORK_ERROR',file=sys.stderr);raise SystemExit(1)
except Exception:
    print('MODEL_RESPONSE_OR_REQUEST_INVALID',file=sys.stderr);raise SystemExit(1)
