#!/usr/bin/env python3
"""WP3 Browser tool acceptance: allowlist, real Chromium, screenshot, cancel."""
import argparse
import base64
import json
import subprocess
import time
import urllib.error
import urllib.request

IMAGE = 'docker.io/agentone/browser-tool:wp3-v2'
DEMO = 'http://agentone-api.agentone-system.svc.cluster.local/browser-demo'
SLOW = 'http://agentone-api.agentone-system.svc.cluster.local/browser-demo/slow'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file',
                    default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence',
                    default='evidence/batch-b/2026-11-21/wp3-browser-tool.json')
    args = ap.parse_args()
    base = args.base.rstrip('/')
    token = json.load(open(args.token_file))[0]['token']

    def req(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            base + path, data=data, method=method,
            headers={'Content-Type': 'application/json',
                     'Authorization': 'Bearer ' + token})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                raw = response.read(4 * 1024 * 1024)
                return response.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read(20000)
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, {'raw': raw.decode(errors='replace')}

    def pod_json(job_id):
        found = subprocess.run(
            ['kubectl', '-n', 'agentone-runtime', 'get', 'pods',
             '-l', 'agentone.io/job=' + job_id, '-o', 'json'],
            capture_output=True, text=True, check=False)
        try:
            items = json.loads(found.stdout or '{}').get('items') or []
        except Exception:
            return None
        return items[0] if items else None

    def wait_state(job_id, wanted, timeout):
        deadline = time.time() + timeout
        state = {}
        while time.time() < deadline:
            _, state = req('GET', '/api/tasks/' + job_id)
            if state.get('state') in wanted:
                return state
            time.sleep(0.3)
        return state

    def decoded(task):
        stdout = str((task.get('result') or {}).get('stdout') or '')
        if stdout.startswith('AGENTONE_BROWSER_RESULT:'):
            raw = base64.b64decode(stdout.split(':', 1)[1])
            return json.loads(raw)
        return json.loads(stdout)

    steps = []
    def check(name, ok, detail=None):
        steps.append({'name': name, 'ok': bool(ok), 'detail': detail or {}})
        print('PASS' if ok else 'FAIL', name, detail or '')

    for label, url, action in (
            ('browser-rejects-unlisted-target', 'https://example.org/', 'inspect'),
            ('browser-rejects-non-http', 'file:///etc/passwd', 'inspect'),
            ('browser-rejects-bad-action', DEMO, 'execute')):
        status, _ = req('POST', '/api/tools/browser',
                        {'url': url, 'action': action})
        check(label, status == 400, {'status': status})

    status, queued = req('POST', '/api/tools/browser',
                         {'url': DEMO, 'action': 'inspect'})
    job = queued.get('job_id')
    running = wait_state(job, ('RUNNING',), 30)
    pod = pod_json(job) if running.get('state') == 'RUNNING' else None
    check('browser-fixed-image',
          pod is not None and pod['spec']['containers'][0].get('image') == IMAGE,
          {'image': (pod or {}).get('spec', {}).get('containers', [{}])[0].get('image')})
    if pod:
        container = pod['spec']['containers'][0]
        sc = container.get('securityContext') or {}
        mounts = {m['mountPath'] for m in container.get('volumeMounts') or []}
        check('browser-sandbox',
              sc.get('runAsNonRoot') is True and sc.get('runAsUser') == 65534
              and sc.get('readOnlyRootFilesystem') is True
              and sc.get('allowPrivilegeEscalation') is False
              and pod['spec'].get('automountServiceAccountToken') is False
              and '/tmp' in mounts and '/dev/shm' in mounts,
              {'securityContext': sc, 'mounts': sorted(mounts)})
    else:
        check('browser-sandbox', False, {'error': 'pod not observed'})
    final = wait_state(job, ('SUCCEEDED', 'FAILED', 'CANCELLED'), 90)
    value = decoded(final) if final.get('state') == 'SUCCEEDED' else {}
    check('browser-real-navigation',
          final.get('state') == 'SUCCEEDED' and value.get('ok') is True
          and value.get('title') == 'AgentOne Browser Demo'
          and 'Chromium 130' in (value.get('chromium') or ''),
          {'state': final.get('state'), 'value': value})
    check('browser-cleanup', pod_json(job) is None, {})

    status, shot = req('POST', '/api/tools/browser',
                       {'url': DEMO, 'action': 'screenshot'})
    shot_final = wait_state(shot.get('job_id'), ('SUCCEEDED', 'FAILED'), 90)
    shot_value = decoded(shot_final) if shot_final.get('state') == 'SUCCEEDED' else {}
    downloads = shot_value.get('downloads') or []
    shot_ok = bool(downloads and downloads[0].get('name') == 'page.png'
                   and downloads[0].get('bytes', 0) > 1000)
    if downloads and downloads[0].get('content_b64'):
        shot_ok = shot_ok and downloads[0]['content_b64'].startswith('iVBOR')
    check('browser-download-dir', shot_ok, {'downloads': downloads})
    check('browser-screenshot-cleanup', pod_json(shot.get('job_id')) is None, {})


    status, ext = req('POST', '/api/tools/browser',
                      {'url': 'https://pypi.org/', 'action': 'inspect'})
    ext_final = wait_state(ext.get('job_id'), ('SUCCEEDED', 'FAILED'), 120)
    ext_value = decoded(ext_final) if ext_final.get('state') == 'SUCCEEDED' else {}
    check('browser-external-egress',
          ext_final.get('state') == 'SUCCEEDED'
          and 'PyPI' in (ext_value.get('title') or ''),
          {'state': ext_final.get('state'),
           'title': ext_value.get('title'),
           'bytes': ext_value.get('bytes')})
    check('browser-external-cleanup', pod_json(ext.get('job_id')) is None, {})

    status, slow = req('POST', '/api/tools/browser',
                       {'url': SLOW, 'action': 'inspect'})
    slow_job = slow.get('job_id')
    running = wait_state(slow_job, ('RUNNING',), 30)
    status, _ = req('POST', '/api/tasks/%s/cancel' % slow_job, {})
    check('browser-cancel-accepted',
          running.get('state') == 'RUNNING' and status == 200,
          {'state': running.get('state'), 'status': status})
    cancelled = wait_state(slow_job, ('CANCELLED',), 60)
    check('browser-cancel-state', cancelled.get('state') == 'CANCELLED',
          {'state': cancelled.get('state')})
    gone = False
    deadline = time.time() + 120
    while time.time() < deadline:
        if pod_json(slow_job) is None:
            gone = True
            break
        time.sleep(3)
    check('browser-cancel-cleanup', gone, {})

    result = {'ok': all(item['ok'] for item in steps), 'base': base,
              'image': IMAGE, 'job': job, 'cancel_job': slow_job,
              'steps': steps}
    import os
    os.makedirs(os.path.dirname(args.evidence) or '.', exist_ok=True)
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
