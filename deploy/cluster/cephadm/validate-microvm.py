"""Run from a cluster node; create only a tagged sandbox and delete it in finally."""
import json
import time
import os
import re
import subprocess
import urllib.request
import urllib.error

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
api = 'http://10.96.188.36:3000'
proxy = 'http://10.96.29.231'
template = 'tpl-7b9d9fccb83c4b9b8e070f92'

def request(method, url, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={'Content-Type': 'application/json', **(headers or {})})
    try:
        with opener.open(req, timeout=120) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        raise RuntimeError(f'HTTP {error.code}: {error.read(1000).decode(errors="replace")}') from error

sid = None
isolated = None
def cli(command):
    return subprocess.check_output(['kubectl', '-n', 'cube-system', 'exec', 'deploy/cube-cubemastercli',
                                   '--', 'sh', '-lc', command], text=True)

def sandbox_row(sandbox_id):
    rows = cli('cubemastercli --address "$CUBEMASTERCLI_ADDRESS" --port "$CUBEMASTERCLI_PORT" cubebox list --all --wide')
    for line in rows.splitlines():
        cols = line.split()
        if cols and cols[0] == sandbox_id and len(cols) >= 6:
            return cols
    raise RuntimeError('Unable to identify sandbox host')

def host_for_sandbox(sandbox_id):
    return sandbox_row(sandbox_id)[5]

try:
    created = json.loads(request('POST', api + '/sandboxes', {'templateID': template,
        'timeout': 600, 'allow_internet_access': False,
        'metadata': {'agentone.validation': 'ceph-s3-20261120'}}))
    sid = created.get('sandboxID') or created.get('sandboxId') or created.get('id')
    if not sid:
        raise RuntimeError('Sandbox ID missing; inspect tagged sandboxes before retry')
    print('SANDBOX_CREATED', sid, flush=True)
    code = "import os,platform; p='/tmp/agentone-validation'; open(p,'w').write('ceph-s3-check'); print('VALIDATION',platform.release(),open(p).read())"
    for attempt in range(10):
        try:
            result = request('POST', proxy + '/execute', {'code': code, 'language': 'python'},
                             {'Host': '49999-' + sid + '.cube.agentone.test'}).decode()
            break
        except RuntimeError as error:
            if 'HTTP 502:' not in str(error) or attempt == 9:
                raise
            time.sleep(2)
    if 'ceph-s3-check' not in result or 'end_of_execution' not in result:
        raise RuntimeError('Guest execution result did not contain expected proof')
    print('GUEST_EXECUTION_PASSED', result[:1000], flush=True)
    origin = host_for_sandbox(sid) if os.getenv('CROSS_NODE') else None
    request('POST', api + '/sandboxes/' + sid + '/pause')
    print('SANDBOX_PAUSED', sid, flush=True)
    if origin:
        for attempt in range(60):
            remote = sandbox_row(sid)[3].lower()
            if remote == 'ready':
                break
            if remote in ('failed', 'error'):
                raise RuntimeError('Pause snapshot remote export failed')
            time.sleep(2)
        else:
            raise RuntimeError('Pause snapshot did not become remote-ready')
        print('REMOTE_SNAPSHOT_READY', flush=True)
        if not re.fullmatch(r'(ebn000[123]|hci0001)', origin):
            raise RuntimeError('Unexpected host: ' + origin)
        isolated = origin
        cli('cubeopscli --address "$CUBEOPSCLI_ADDRESS" --port "$CUBEOPSCLI_PORT" node isolate ' + origin)
        print('NODE_ISOLATED', origin, flush=True)
        # CubeMaster refreshes node state asynchronously from CubeOps.
        time.sleep(10)
    request('POST', api + '/sandboxes/' + sid + '/resume', {'timeout': 600})
    print('SANDBOX_RESUMED', sid, flush=True)
    if origin:
        destination = host_for_sandbox(sid)
        print('RESUME_NODE', destination, flush=True)
        if destination == origin:
            raise RuntimeError('Resume remained on the original node')
    for attempt in range(15):
        try:
            result = request('POST', proxy + '/execute', {'code': "print('RESTORED',open('/tmp/agentone-validation').read())", 'language': 'python'},
                             {'Host': '49999-' + sid + '.cube.agentone.test'}).decode()
            break
        except RuntimeError as error:
            if 'HTTP 502:' not in str(error) or attempt == 14:
                raise
            time.sleep(2)
    if 'ceph-s3-check' not in result or 'end_of_execution' not in result:
        raise RuntimeError('Persisted guest data not recovered after resume')
    print('PAUSE_RESUME_DATA_PASSED', flush=True)
finally:
    if isolated:
        cli('cubeopscli --address "$CUBEOPSCLI_ADDRESS" --port "$CUBEOPSCLI_PORT" node unisolate ' + isolated)
        print('NODE_UNISOLATED', isolated, flush=True)
    if sid:
        request('DELETE', api + '/sandboxes/' + sid)
        print('SANDBOX_DELETE_REQUESTED', sid, flush=True)
