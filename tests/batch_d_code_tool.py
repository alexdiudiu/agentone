#!/usr/bin/env python3
"""WP3 fixed code tool acceptance: sandbox, real run, cancel, cleanup."""
import argparse
import json
import subprocess
import time
import urllib.error
import urllib.request

IMAGE = 'docker.io/agentone/code-tool:wp3-v1'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file',
                    default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence',
                    default='evidence/batch-b/2026-11-21/wp3-code-tool.json')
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

    def api(method, path, body=None):
        status, data = req(method, path, body)
        if status >= 400:
            raise RuntimeError('%s %s -> %s %s' % (method, path, status, data))
        return data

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

    steps = []
    def check(name, ok, detail=None):
        steps.append({'name': name, 'ok': bool(ok), 'detail': detail or {}})
        print('PASS' if ok else 'FAIL', name, detail or '')

    status, _ = req('POST', '/api/tools/code', {'code': ''})
    check('code-tool-rejects-empty', status == 400, {'status': status})

    # Real run: sleep briefly so the sandbox can be inspected while alive.
    status, run = req('POST', '/api/tools/code', {
        'code': 'import time\ntime.sleep(3)\nprint("wp3-code-ok", 6 * 7)\n'})
    job = run.get('job_id')
    task = wait_state(job, ('RUNNING',), 30)
    pod = pod_json(job) if task.get('state') == 'RUNNING' else None
    check('code-tool-runs-in-fixed-image',
          pod is not None and (pod['spec']['containers'][0].get('image') == IMAGE),
          {'image': (pod or {}).get('spec', {}).get('containers', [{}])[0].get('image')})
    if pod:
        container = pod['spec']['containers'][0]
        sc = container.get('securityContext') or {}
        psc = pod['spec'].get('securityContext') or {}
        check('code-tool-sandbox',
              sc.get('runAsNonRoot') is True
              and sc.get('runAsUser') == 65534
              and sc.get('readOnlyRootFilesystem') is True
              and sc.get('allowPrivilegeEscalation') is False
              and pod['spec'].get('automountServiceAccountToken') is False,
              {'securityContext': sc, 'podSecurityContext': psc,
               'serviceAccountName': pod['spec'].get('serviceAccountName')})
    else:
        check('code-tool-sandbox', False, {'error': 'pod not observed'})
    final = wait_state(job, ('SUCCEEDED', 'FAILED', 'CANCELLED'), 90)
    stdout = str((final.get('result') or {}).get('stdout') or '')
    check('code-tool-real-run',
          final.get('state') == 'SUCCEEDED' and final.get('exit_code') == 0
          and 'wp3-code-ok 42' in stdout,
          {'state': final.get('state'), 'exit_code': final.get('exit_code'),
           'stdout': stdout[:200]})
    cleanup = pod_json(job)
    check('code-tool-cleanup', cleanup is None,
          {'pod': (cleanup or {}).get('metadata', {}).get('name')})

    # Cancel a long-running call; the Pod must not outlive the task.
    status, long_run = req('POST', '/api/tools/code', {
        'code': 'import time\nprint("started", flush=True)\ntime.sleep(300)\n'})
    cancel_job = long_run.get('job_id')
    running = wait_state(cancel_job, ('RUNNING',), 30)
    status, _ = req('POST', '/api/tasks/%s/cancel' % cancel_job, {})
    check('code-tool-cancel-accepted',
          running.get('state') == 'RUNNING' and status == 200,
          {'state': running.get('state'), 'status': status})
    cancelled = wait_state(cancel_job, ('CANCELLED',), 60)
    check('code-tool-cancel-state', cancelled.get('state') == 'CANCELLED',
          {'state': cancelled.get('state')})
    gone = False
    deadline = time.time() + 120
    while time.time() < deadline:
        if pod_json(cancel_job) is None:
            gone = True
            break
        time.sleep(3)
    check('code-tool-cancel-cleanup', gone, {})

    result = {'ok': all(item['ok'] for item in steps), 'base': base,
              'image': IMAGE, 'job': job, 'cancel_job': cancel_job,
              'steps': steps}
    import os
    os.makedirs(os.path.dirname(args.evidence) or '.', exist_ok=True)
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
