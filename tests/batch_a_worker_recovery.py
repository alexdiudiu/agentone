#!/usr/bin/env python3
"""Batch A worker-termination product recovery drill.

Runs on a control node with kubectl access.  It creates a slow BYO turn
(no model call), waits until the runtime exists, deletes all worker Pods, then
verifies product/ledger/runtime convergence and that artifacts/usage are not
duplicated.

The test user token is read from a root-only JSON file (trial accounts) and is
never printed.  This script deletes worker Pods; do not run it while other
acceptance work is active.
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

SLOW_SOURCE = '''import pathlib, time
def execute(context, call):
    root = pathlib.Path(context.get('workspace', {}).get('path') or '/tmp/agentone-workspace')
    (root / 'slow-artifact.txt').write_text('created-before-kill', encoding='utf-8')
    time.sleep(180)
    return {'assistant_message': 'slow done',
            'result': {'artifact': 'slow-artifact.txt'},
            'workspace_commit': {'files': ['slow-artifact.txt']},
            'checkpoint': {}}
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file', default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence', default='evidence/batch-a/2026-11-21/worker-recovery.json')
    ap.add_argument('--wait', type=int, default=300)
    args = ap.parse_args()

    token = json.load(open(args.token_file))[0]['token']

    def api(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(args.base.rstrip('/') + path, data=data,
                                     method=method,
                                     headers={'Content-Type': 'application/json',
                                              'Authorization': 'Bearer ' + token})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raise RuntimeError('HTTP %s %s %s' % (exc.code, path,
                                                  exc.read(500).decode(errors='replace')))

    def kubectl(*argv):
        return subprocess.run(['kubectl'] + list(argv), capture_output=True,
                              text=True, check=False)

    def wait(fn, timeout, label, interval=2):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = fn()
            if last:
                return last
            time.sleep(interval)
        raise TimeoutError('%s (last=%r)' % (label, last))

    result = {'base': args.base}
    # Unique names are not needed for the resource objects; IDs are unique.
    agent = api('POST', '/api/agents', {'name': 'recovery-worker-kill',
                                        'runtime_kind': 'container', 'spec': {}})['id']
    api('POST', '/api/agents/%s/draft' % agent,
        {'mode': 'byo', 'runtime_kind': 'container', 'source': SLOW_SOURCE})
    version = api('POST', '/api/agents/%s/versions' % agent, {})
    publication = api('POST', '/api/agents/%s/publications' % agent,
                      {'version_id': version['id']})
    deployment = api('POST', '/api/agents/%s/deployments' % agent,
                     {'publication_id': publication['id'], 'name': 'recovery-service'})
    session = api('POST', '/api/deployments/%s/sessions' % deployment['id'],
                  {'title': 'worker-kill-drill'})
    files_before = api('GET', '/api/sessions/%s/files' % session['id'])['items']
    usage_before = api('GET', '/api/usage')['totals']
    turn = api('POST', '/api/sessions/%s/turns' % session['id'],
               {'input': 'start slow turn'})
    job_id = turn['job_id']
    result.update({'agent': agent, 'version': version['id'],
                   'deployment': deployment['id'], 'session': session['id'],
                   'turn': turn['id'], 'job': job_id,
                   'files_before': files_before, 'usage_before': usage_before})

    job = wait(lambda: (lambda j: j if j.get('state') == 'RUNNING' else None)
               (api('GET', '/api/tasks/' + job_id)), args.wait, 'job RUNNING')
    ref = job.get('runtime_ref')
    if not ref:
        raise RuntimeError('job RUNNING without runtime_ref')
    wait(lambda: kubectl('-n', 'agentone-runtime', 'get', 'pod', ref).returncode == 0,
         args.wait, 'runtime pod exists')
    result['runtime_ref'] = ref
    result['job_before_kill'] = {'state': job.get('state'),
                                 'runtime_state': job.get('runtime_state'),
                                 'release_state': job.get('release_state')}

    killed = kubectl('-n', 'agentone-system', 'delete', 'pod',
                     '-l', 'app=agentone-worker', '--wait=false')
    result['kill_rc'] = killed.returncode
    result['kill_output'] = (killed.stdout + killed.stderr).strip()[:500]

    # Lease is 60s; reconciler runs every 5s.  Allow release/reclaim time.
    final_job = wait(lambda: (lambda j: j if j.get('state') in
                              ('FAILED', 'SUCCEEDED', 'CANCELLED') else None)
                     (api('GET', '/api/tasks/' + job_id)), args.wait,
                     'job terminal')
    final_turn = wait(lambda: (lambda t: t if t.get('state') in
                               ('FAILED', 'SUCCEEDED', 'CANCELLED') else None)
                      (api('GET', '/api/turns/' + turn['id'])), args.wait,
                      'turn terminal')
    released = wait(lambda: (lambda j: j if j.get('release_state') == 'RELEASED'
                             else None)(api('GET', '/api/tasks/' + job_id)),
                    args.wait, 'runtime released')
    gone = wait(lambda: kubectl('-n', 'agentone-runtime', 'get', 'pod', ref)
                .returncode != 0, args.wait, 'runtime pod deleted')

    files_after = api('GET', '/api/sessions/%s/files' % session['id'])['items']
    usage_after = api('GET', '/api/usage')['totals']
    session_after = api('GET', '/api/sessions/' + session['id'])
    execution = (api('GET', '/api/turns/' + turn['id']).get('execution') or {})

    checks = {
        'job_failed': final_job.get('state') == 'FAILED',
        'turn_failed': final_turn.get('state') == 'FAILED',
        'execution_failed': execution.get('state') == 'FAILED',
        'runtime_released': released.get('release_state') == 'RELEASED',
        'runtime_pod_gone': gone,
        'session_active': session_after.get('state') == 'ACTIVE',
        'no_slow_artifact': not any(f['name'] == 'slow-artifact.txt'
                                    for f in files_after),
        'no_duplicate_turn_usage':
            usage_after.get('turn', 0) - usage_before.get('turn', 0) == 1,
        'no_model_calls': usage_after.get('model_call', 0) ==
                          usage_before.get('model_call', 0),
        'file_set_unchanged': files_after == files_before,
    }
    result.update({'job_final': final_job, 'turn_final': final_turn,
                   'execution': execution, 'files_after': files_after,
                   'usage_after': usage_after, 'session_after': session_after,
                   'checks': checks, 'ok': all(checks.values())})
    print(json.dumps(result, indent=2, ensure_ascii=False))
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(json.dumps({'ok': False, 'error': str(exc)}, ensure_ascii=False))
        raise
