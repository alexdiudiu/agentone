#!/usr/bin/env python3
"""Batch B WP1 acceptance: application credential, end-user isolation, files.

Runs on a control node.  Uses a developer token from the trial-account file and
prints only ids/checks; application credentials are written to a 0600 env file.
"""
import argparse
import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.request
import uuid

CSV = b"name,amount\nA,10\nB,20\nC,30\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file',
                    default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence',
                    default='evidence/batch-b/2026-11-21/wp1-acceptance.json')
    ap.add_argument('--app-env',
                    default='evidence/batch-b/2026-11-21/customer-app.env')
    args = ap.parse_args()
    base = args.base.rstrip('/')
    owner_token = json.load(open(args.token_file))[0]['token']
    suffix = uuid.uuid4().hex[:8]

    def request(method, path, body=None, token=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        h = {'Content-Type': 'application/json'}
        if token:
            h['Authorization'] = 'Bearer ' + token
        h.update(headers or {})
        req = urllib.request.Request(base + path, data=data, method=method,
                                     headers=h)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                raw = r.read(4 * 1024 * 1024)
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read(20000)
            try:
                body = json.loads(raw)
            except Exception:
                body = {'raw': raw.decode(errors='replace')}
            return exc.code, body

    def api(method, path, body=None):
        status, data = request(method, path, body, owner_token)
        if status >= 400:
            raise RuntimeError('owner %s %s -> %s %s' % (method, path, status, data))
        return data

    def signed(token, app_id, user):
        ts = str(int(time.time()))
        sig = hmac.new(token.encode(), ('%s:%s:%s' % (app_id, user, ts)).encode(),
                       hashlib.sha256).hexdigest()
        return {'X-AgentOne-End-User': user, 'X-AgentOne-Timestamp': ts,
                'X-AgentOne-Signature': sig}

    def endpoint(method, deployment, app_id, token, user, path, body=None):
        return request(method,
                       '/v1/endpoints/%s%s' % (deployment, path),
                       body, token, signed(token, app_id, user))

    def endpoint_raw(deployment, app_id, token, user, path):
        req = urllib.request.Request(
            base + '/v1/endpoints/%s%s' % (deployment, path),
            headers={'Authorization': 'Bearer ' + token,
                     **signed(token, app_id, user)})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.status, r.read(4 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(2000)

    steps = []
    def check(name, condition, detail=None):
        steps.append({'name': name, 'ok': bool(condition),
                      'detail': detail or {}})
        print('PASS' if condition else 'FAIL', name, detail or '')

    # A real configured deployment owned by the trial developer.
    agent = api('POST', '/api/agents', {
        'name': 'batch-b-app-' + suffix, 'runtime_kind': 'container',
        'spec': {}})['id']
    api('POST', '/api/agents/%s/draft' % agent, {
        'mode': 'configured', 'runtime_kind': 'container',
        'system_prompt': ('You are a CSV analyst. Use summarize_csv for exact '
                          'facts, answer in concise Chinese and write report.md. '
                          'Never overwrite input files.')})
    version = api('POST', '/api/agents/%s/versions' % agent, {})
    publication = api('POST', '/api/agents/%s/publications' % agent,
                      {'version_id': version['id']})
    deployment = api('POST', '/api/agents/%s/deployments' % agent, {
        'publication_id': publication['id'], 'name': 'batch-b-service'})
    dep = deployment['id']

    apps = {}
    for key in ('a', 'b'):
        app = api('POST', '/api/applications', {'name': 'batch-b-%s-%s' % (key, suffix)})
        cred = api('POST', '/api/applications/%s/credentials' % app['id'],
                   {'label': 'acceptance'})
        api('POST', '/api/applications/%s/deployments' % app['id'],
            {'deployment_id': dep})
        apps[key] = {'id': app['id'], 'token': cred['token'],
                     'credential_id': cred['id']}
    check('application-created-and-bound',
          all(a['id'] and a['token'] for a in apps.values()),
          {'deployment': dep, 'apps': [a['id'] for a in apps.values()]})

    # Application credential cannot use the console management API.
    status, _ = request('GET', '/api/me', token=apps['a']['token'])
    check('app-credential-cannot-use-management-api', status == 401,
          {'status': status})

    # Bad/missing end-user assertion and unbound deployment are rejected.
    status, _ = request('POST', '/v1/endpoints/%s/sessions' % dep,
                        {'title': 'no-signature'}, apps['a']['token'])
    check('missing-end-user-assertion-401', status == 401, {'status': status})
    wrong = signed(apps['a']['token'], apps['a']['id'], 'alice')
    wrong['X-AgentOne-Signature'] = '0' * 64
    status, _ = request('POST', '/v1/endpoints/%s/sessions' % dep,
                        {'title': 'bad-signature'}, apps['a']['token'], wrong)
    check('bad-end-user-signature-401', status == 401, {'status': status})
    status, _ = request('POST', '/v1/endpoints/%s/sessions' % str(uuid.uuid4()),
                        {'title': 'wrong-deployment'},
                        apps['a']['token'],
                        signed(apps['a']['token'], apps['a']['id'], 'alice'))
    check('unbound-deployment-401', status == 401, {'status': status})

    sessions = {}
    for key, user in (('a', 'alice'), ('a', 'bob'), ('b', 'alice')):
        status, body = endpoint('POST', dep, apps[key]['id'],
                                apps[key]['token'], user, '/sessions',
                                {'title': 'b-%s-%s' % (key, user)})
        if status != 201:
            raise RuntimeError('session create %s/%s -> %s %s'
                               % (key, user, status, body))
        sessions[(key, user)] = body
        assert body['application_id'] == apps[key]['id']
        assert body['end_user_id'] == user
    check('app-user-sessions-created', len(sessions) == 3,
          {'sessions': [v['id'] for v in sessions.values()]})

    def get_session(key, user, target):
        status, body = endpoint('GET', dep, apps[key]['id'],
                                apps[key]['token'], user,
                                '/sessions/' + target)
        return status, body

    same = get_session('a', 'alice', sessions[('a', 'alice')]['id'])[0]
    cross_user = get_session('a', 'bob', sessions[('a', 'alice')]['id'])[0]
    cross_app = get_session('b', 'alice', sessions[('a', 'alice')]['id'])[0]
    check('session-scope-cross-user-denied', same == 200 and cross_user == 404,
          {'same': same, 'cross_user': cross_user})
    check('session-scope-cross-app-same-user-denied',
          cross_app == 404, {'cross_app': cross_app})

    # Upload to A/alice only; B/alice with the same end-user must not see it.
    status, _ = endpoint('POST', dep, apps['a']['id'], apps['a']['token'],
                         'alice', '/sessions/%s/files' % sessions[('a', 'alice')]['id'],
                         {'name': 'data.csv',
                          'content_b64': base64.b64encode(CSV).decode()})
    check('workspace-upload', status == 200, {'status': status})
    status, body = endpoint('GET', dep, apps['a']['id'], apps['a']['token'],
                            'alice', '/sessions/%s/files' % sessions[('a', 'alice')]['id'])
    check('workspace-owner-sees-file', status == 200 and
          any(f['name'] == 'data.csv' for f in body.get('items', [])),
          {'files': [f['name'] for f in body.get('items', [])]})
    status, body = endpoint('GET', dep, apps['b']['id'], apps['b']['token'],
                            'alice', '/sessions/%s/files' % sessions[('b', 'alice')]['id'])
    check('other-app-same-user-no-file', status == 200 and not body.get('items'),
          {'items': body.get('items')})

    # Real turn through the application endpoint.
    status, turn = endpoint('POST', dep, apps['a']['id'], apps['a']['token'],
                            'alice', '/sessions/%s/turns' % sessions[('a', 'alice')]['id'],
                            {'input': '请分析 data.csv 的行数和 amount 合计。'})
    if status != 201:
        raise RuntimeError('turn create -> %s %s' % (status, turn))
    deadline = time.time() + 900
    final = None
    while time.time() < deadline:
        status, body = endpoint('GET', dep, apps['a']['id'], apps['a']['token'],
                                'alice', '/sessions/' + sessions[('a', 'alice')]['id'])
        final = next((t for t in body.get('turns', []) if t.get('id') == turn['id']), None)
        if final and final.get('state') in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
            break
        time.sleep(3)
    check('real-turn-succeeded', bool(final) and final.get('state') == 'SUCCEEDED',
          {'state': (final or {}).get('state'), 'error': (final or {}).get('error')})
    status, raw = endpoint_raw(dep, apps['a']['id'], apps['a']['token'],
                               'alice', '/sessions/%s/files/report.md'
                               % sessions[('a', 'alice')]['id'])
    check('report-download', status == 200 and len(raw) > 0,
          {'bytes': len(raw) if isinstance(raw, bytes) else None})

    # Revocation is immediate.
    status, _ = request('DELETE', '/api/applications/%s/credentials/%s'
                        % (apps['b']['id'], apps['b']['credential_id']),
                        token=owner_token)
    status2, _ = endpoint('GET', dep, apps['b']['id'], apps['b']['token'],
                          'alice', '/sessions/' + sessions[('b', 'alice')]['id'])
    check('revoked-credential-401', status == 200 and status2 == 401,
          {'revoke': status, 'after': status2})

    result = {'ok': all(s['ok'] for s in steps), 'base': base,
              'deployment': dep, 'application_a': apps['a']['id'],
              'application_b': apps['b']['id'], 'steps': steps}
    import os
    os.makedirs(os.path.dirname(args.app_env) or '.', exist_ok=True)
    os.makedirs(os.path.dirname(args.evidence) or '.', exist_ok=True)
    with open(args.app_env, 'w') as fh:
        fh.write('AGENTONE_BASE_URL=%s\nAGENTONE_APP_ID=%s\n'
                 'AGENTONE_APP_TOKEN=%s\nAGENTONE_DEPLOYMENT_ID=%s\n'
                 % (base, apps['a']['id'], apps['a']['token'], dep))
    os.chmod(args.app_env, 0o600)
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
