"""Compare proxy and direct endpoint for one temporary sandbox on ebn0003."""
import json
import re
import subprocess
import time
import urllib.request

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
api = 'http://10.96.188.36:3000'
sid = None
def cli(cmd):
    return subprocess.check_output(['kubectl', '-n', 'cube-system', 'exec', 'deploy/cube-cubemastercli', '--', 'sh', '-lc', cmd], text=True)
def req(method, url, data=None, host=None):
    body = json.dumps(data).encode() if data is not None else None
    headers = {'Content-Type': 'application/json'}
    if host: headers['Host'] = host
    with opener.open(urllib.request.Request(url, data=body, headers=headers, method=method), timeout=30) as r:
        return r.read()
try:
    cli('cubeopscli --address "$CUBEOPSCLI_ADDRESS" --port "$CUBEOPSCLI_PORT" node isolate ebn0001')
    cli('cubeopscli --address "$CUBEOPSCLI_ADDRESS" --port "$CUBEOPSCLI_PORT" node isolate ebn0002')
    time.sleep(10)
    sid = json.loads(req('POST', api + '/sandboxes', {'templateID': 'tpl-7b9d9fccb83c4b9b8e070f92', 'timeout': 300, 'metadata': {'agentone.validation':'proxy-locality'}}))['sandboxID']
    print('SANDBOX', sid, flush=True)
    info = cli('cubemastercli --address "$CUBEMASTERCLI_ADDRESS" --port "$CUBEMASTERCLI_PORT" cubebox info -s ' + sid + ' -p 49999')
    match = re.search(r'EXPOSED_ENDPOINT\s+(\d+\.\d+\.\d+\.\d+:\d+)', info)
    if not match: raise RuntimeError('Missing endpoint')
    endpoint = match.group(1)
    print('ENDPOINT', endpoint, flush=True)
    if not endpoint.startswith('172.16.3.14:'):
        raise RuntimeError('Test sandbox was not placed on the proxy node')
    time.sleep(5)
    payload = {'code': "print('PROXY_CHECK')", 'language': 'python'}
    for label, url, host in [('direct', 'http://' + endpoint + '/execute', None), ('proxy', 'http://10.96.29.231/execute', '49999-' + sid + '.cube.agentone.test')]:
        try:
            result = req('POST', url, payload, host).decode()
            print(label, 'OK' if 'PROXY_CHECK' in result else 'unexpected response', flush=True)
        except Exception as error: print(label, type(error).__name__, str(error), flush=True)
finally:
    cli('cubeopscli --address "$CUBEOPSCLI_ADDRESS" --port "$CUBEOPSCLI_PORT" node unisolate ebn0002')
    cli('cubeopscli --address "$CUBEOPSCLI_ADDRESS" --port "$CUBEOPSCLI_PORT" node unisolate ebn0001')
    print('NODE_UNISOLATED', flush=True)
    if sid:
        req('DELETE', api + '/sandboxes/' + sid)
        print('SANDBOX_DELETED', flush=True)
