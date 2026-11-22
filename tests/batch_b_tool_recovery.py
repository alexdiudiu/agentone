#!/usr/bin/env python3
"""Worker-loss drill for the fixed code tool (no duplicate/lingering pod)."""
import argparse
import json
import subprocess
import time
import urllib.error
import urllib.request


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file',
                    default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence',
                    default='evidence/batch-b/2026-11-21/code-tool-recovery.json')
    ap.add_argument('--wait', type=int, default=360)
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
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read(500)
            return exc.code, {'error': raw.decode(errors='replace')}

    def kubectl(*argv):
        return subprocess.run(['kubectl'] + list(argv), capture_output=True,
                              text=True, check=False)

    def wait(fn, label, timeout=None):
        deadline = time.time() + (timeout or args.wait)
        last = None
        while time.time() < deadline:
            last = fn()
            if last:
                return last
            time.sleep(2)
        raise TimeoutError('%s (last=%r)' % (label, last))

    status, queued = req('POST', '/api/tools/code', {
        'code': 'import time\ntime.sleep(300)\n'})
    if status != 202:
        raise RuntimeError('enqueue failed: %s %s' % (status, queued))
    job_id = queued['job_id']
    job = wait(lambda: (lambda j: j if j.get('state') == 'RUNNING' else None)
               (req('GET', '/api/tasks/' + job_id)[1]), 'code tool RUNNING')
    ref = job.get('runtime_ref')
    if not ref:
        raise RuntimeError('RUNNING without runtime_ref')
    wait(lambda: kubectl('-n', 'agentone-runtime', 'get', 'pod', ref).returncode == 0,
         'code tool pod exists')

    killed = kubectl('-n', 'agentone-system', 'delete', 'pod',
                     '-l', 'app=agentone-worker', '--wait=false')
    final = wait(lambda: (lambda j: j if j.get('state') in
                          ('FAILED', 'SUCCEEDED', 'CANCELLED') else None)
                 (req('GET', '/api/tasks/' + job_id)[1]), 'code tool terminal')
    released = wait(lambda: (lambda j: j if j.get('release_state') == 'RELEASED'
                             else None)(req('GET', '/api/tasks/' + job_id)[1]),
                    'code tool released')
    gone = wait(lambda: kubectl('-n', 'agentone-runtime', 'get', 'pod', ref)
                .returncode != 0, 'code tool pod deleted')
    checks = {
        'worker_kill_accepted': killed.returncode == 0,
        'job_failed': final.get('state') == 'FAILED',
        'runtime_released': released.get('release_state') == 'RELEASED',
        'runtime_pod_gone': gone,
    }
    result = {'ok': all(checks.values()), 'job': job_id, 'ref': ref,
              'kill_output': (killed.stdout + killed.stderr).strip()[:500],
              'job_final': final, 'checks': checks}
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
