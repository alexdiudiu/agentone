#!/usr/bin/env python3
"""Credential revocation + in-flight cancel convergence for one app turn."""
import argparse
import hashlib
import hmac
import json
import subprocess
import time
import urllib.error
import urllib.request
import uuid

SLOW = '''import pathlib, time
def execute(context, call):
    root = pathlib.Path(context.get('workspace', {}).get('path') or '/tmp/agentone-workspace')
    (root / 'never-committed.txt').write_text('before cancel', encoding='utf-8')
    time.sleep(180)
    return {'assistant_message': 'slow done', 'result': {}, 'workspace_commit': {'files': []}, 'checkpoint': {}}
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file',
                    default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence',
                    default='evidence/batch-b/2026-11-21/revocation-cancel.json')
    ap.add_argument('--wait', type=int, default=300)
    args = ap.parse_args()
    base = args.base.rstrip('/')
    token = json.load(open(args.token_file))[0]['token']
    suffix = uuid.uuid4().hex[:8]

    def req(method, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        h = {'Content-Type': 'application/json'}
        h.update(headers or {})
        request = urllib.request.Request(base + path, data=data, method=method,
                                         headers=h)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read(500)
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, {'raw': raw.decode(errors='replace')}

    def api(method, path, body=None):
        status, data = req(method, path, body,
                           {'Authorization': 'Bearer ' + token})
        if status >= 400:
            raise RuntimeError('%s %s -> %s %s' % (method, path, status, data))
        return data

    def signed(app_id, user):
        ts = str(int(time.time()))
        sig = hmac.new(app_token.encode(),
                       ('%s:%s:%s' % (app_id, user, ts)).encode(),
                       hashlib.sha256).hexdigest()
        return {'Authorization': 'Bearer ' + app_token,
                'X-AgentOne-End-User': user,
                'X-AgentOne-Timestamp': ts,
                'X-AgentOne-Signature': sig,
                'Content-Type': 'application/json'}

    def wait(fn, label, timeout=None):
        deadline = time.time() + (timeout or args.wait)
        last = None
        while time.time() < deadline:
            last = fn()
            if last:
                return last
            time.sleep(2)
        raise TimeoutError('%s (last=%r)' % (label, last))

    agent = api('POST', '/api/agents', {
        'name': 'revoke-cancel-' + suffix, 'runtime_kind': 'container',
        'spec': {}})['id']
    api('POST', '/api/agents/%s/draft' % agent, {
        'mode': 'byo', 'runtime_kind': 'container', 'source': SLOW})
    version = api('POST', '/api/agents/%s/versions' % agent, {})
    publication = api('POST', '/api/agents/%s/publications' % agent,
                      {'version_id': version['id']})
    deployment = api('POST', '/api/agents/%s/deployments' % agent, {
        'publication_id': publication['id'], 'name': 'revoke-cancel-service'})
    app = api('POST', '/api/applications', {'name': 'revoke-app-' + suffix})
    credential = api('POST', '/api/applications/%s/credentials' % app['id'],
                     {'label': 'revocation-drill'})
    app_token = credential['token']
    api('POST', '/api/applications/%s/deployments' % app['id'],
        {'deployment_id': deployment['id']})
    headers = signed(app['id'], 'alice')
    status, session = req('POST', '/v1/endpoints/%s/sessions' % deployment['id'],
                          {'title': 'revocation-session'}, headers)
    if status != 201:
        raise RuntimeError('session create failed: %s %s' % (status, session))
    session_id = session['id']
    files_before = api('GET', '/api/sessions/%s/files' % session_id)['items']
    usage_before = api('GET', '/api/usage')['totals']
    status, turn = req('POST', '/v1/endpoints/%s/sessions/%s/turns'
                       % (deployment['id'], session_id),
                       {'input': 'start slow app turn'}, headers)
    if status != 201:
        raise RuntimeError('turn create failed: %s %s' % (status, turn))
    turn_id, job_id = turn['id'], turn['job_id']
    job = wait(lambda: (lambda j: j if j.get('state') == 'RUNNING' else None)
               (api('GET', '/api/tasks/' + job_id)), 'app turn RUNNING')
    ref = job.get('runtime_ref')
    wait(lambda: subprocess.run(
        ['kubectl', '-n', 'agentone-runtime', 'get', 'pod', ref],
        capture_output=True).returncode == 0, 'app turn pod exists')

    api('DELETE', '/api/applications/%s/credentials/%s'
        % (app['id'], credential['id']))
    status, denied = req('POST', '/v1/endpoints/%s/sessions' % deployment['id'],
                         {'title': 'after-revoke'}, signed(app['id'], 'alice'))
    status_cancel, _ = req('POST', '/api/turns/%s/cancel' % turn_id, {},
                           {'Authorization': 'Bearer ' + token})
    final_turn = wait(lambda: (lambda t: t if t.get('state') in
                               ('FAILED', 'SUCCEEDED', 'CANCELLED') else None)
                      (api('GET', '/api/turns/' + turn_id)), 'app turn terminal')
    final_job = wait(lambda: (lambda j: j if j.get('state') in
                              ('FAILED', 'SUCCEEDED', 'CANCELLED') else None)
                     (api('GET', '/api/tasks/' + job_id)), 'app job terminal')
    released = wait(lambda: (lambda j: j if j.get('release_state') == 'RELEASED'
                             else None)(api('GET', '/api/tasks/' + job_id)),
                    'app runtime released')
    gone = wait(lambda: subprocess.run(
        ['kubectl', '-n', 'agentone-runtime', 'get', 'pod', ref],
        capture_output=True).returncode != 0, 'app turn pod deleted')
    files_after = api('GET', '/api/sessions/%s/files' % session_id)['items']
    usage_after = api('GET', '/api/usage')['totals']
    execution = (api('GET', '/api/turns/' + turn_id).get('execution') or {})
    checks = {
        'credential_revoked_401': status == 401,
        'cancel_accepted': status_cancel == 200,
        'turn_cancelled': final_turn.get('state') == 'CANCELLED',
        'job_cancelled': final_job.get('state') == 'CANCELLED',
        'execution_cancelled': execution.get('state') == 'CANCELLED',
        'runtime_released': released.get('release_state') == 'RELEASED',
        'runtime_pod_gone': gone,
        'no_uncommitted_artifact': not any(
            f['name'] == 'never-committed.txt' for f in files_after),
        'files_unchanged': files_after == files_before,
        'single_turn_usage': usage_after.get('turn', 0)
        - usage_before.get('turn', 0) == 1,
        'no_model_usage': usage_after.get('model_call', 0)
        == usage_before.get('model_call', 0),
    }
    result = {'ok': all(checks.values()), 'app': app['id'],
              'deployment': deployment['id'], 'session': session_id,
              'turn': turn_id, 'job': job_id, 'ref': ref,
              'denied': denied, 'turn_final': final_turn,
              'job_final': final_job, 'execution': execution,
              'checks': checks}
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
