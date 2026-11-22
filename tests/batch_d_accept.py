#!/usr/bin/env python3
"""WP3 BYO image acceptance: immutable image, health/readiness, real turn, artifact, cleanup."""
import argparse
import base64
import json
import subprocess
import time
import urllib.error
import urllib.request
import uuid

IMAGE = 'docker.io/agentone/byo-image-agent:wp3-v2'
DIGEST = 'sha256:d448ae9e7d70a37148155e4b4ba7088e03a9350bb338a1e04e3145f8cc163454'
CSV = b'name,amount\nA,10\nB,20\nC,30\n'


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file',
                    default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence',
                    default='evidence/batch-b/2026-11-21/wp3-byo-image.json')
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
                payload = json.loads(raw)
            except Exception:
                payload = {'raw': raw.decode(errors='replace')}
            return exc.code, payload

    def raw(path):
        request = urllib.request.Request(
            base + path, headers={'Authorization': 'Bearer ' + token})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                return response.status, response.read(4 * 1024 * 1024)
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(2000)

    def api(method, path, body=None):
        status, data = req(method, path, body)
        if status >= 400:
            raise RuntimeError('%s %s -> %s %s' % (method, path, status, data))
        return data

    steps = []
    def check(name, ok, detail=None):
        steps.append({'name': name, 'ok': bool(ok), 'detail': detail or {}})
        print('PASS' if ok else 'FAIL', name, detail or '')

    suffix = uuid.uuid4().hex[:8]
    # Negative: unallowlisted repository and invalid digest.
    agent_bad = api('POST', '/api/agents', {
        'name': 'byo-bad-' + suffix, 'runtime_kind': 'container', 'spec': {}})['id']
    status, _ = req('POST', '/api/agents/%s/draft' % agent_bad, {
        'mode': 'byo_image', 'runtime_kind': 'container',
        'image_ref': 'evil.example/agent:latest', 'image_digest': DIGEST})
    check('unallowlisted-image-rejected', status == 400, {'status': status})
    status, _ = req('POST', '/api/agents/%s/draft' % agent_bad, {
        'mode': 'byo_image', 'runtime_kind': 'container',
        'image_ref': IMAGE, 'image_digest': 'sha256:short'})
    check('invalid-digest-rejected', status == 400, {'status': status})
    status, _ = req('POST', '/api/agents/%s/draft' % agent_bad, {
        'mode': 'byo_image', 'runtime_kind': 'cube',
        'image_ref': IMAGE, 'image_digest': DIGEST})
    check('byo-image-cube-rejected', status == 400, {'status': status})

    agent = api('POST', '/api/agents', {
        'name': 'byo-image-' + suffix, 'runtime_kind': 'container',
        'spec': {}})['id']
    api('POST', '/api/agents/%s/draft' % agent, {
        'mode': 'byo_image', 'runtime_kind': 'container',
        'image_ref': IMAGE, 'image_digest': DIGEST})
    version = api('POST', '/api/agents/%s/versions' % agent, {})
    check('immutable-image-stored',
          version.get('source_sha256') is None, {'version': version})
    publication = api('POST', '/api/agents/%s/publications' % agent,
                      {'version_id': version['id']})
    deployment = api('POST', '/api/agents/%s/deployments' % agent, {
        'publication_id': publication['id'], 'name': 'byo-image-service'})
    session = api('POST', '/api/deployments/%s/sessions' % deployment['id'],
                  {'title': 'byo-image-session'})
    api('POST', '/api/sessions/%s/files' % session['id'], {
        'name': 'data.csv', 'content_b64': base64.b64encode(CSV).decode()})
    turn = api('POST', '/api/sessions/%s/turns' % session['id'],
               {'input': '请分析 data.csv 并写出 report.md。'})
    deadline = time.time() + 900
    final = {}
    while time.time() < deadline:
        status, final = req('GET', '/api/turns/' + turn['id'])
        if final.get('state') in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
            break
        time.sleep(3)
    check('byo-image-turn-succeeded', final.get('state') == 'SUCCEEDED',
          {'state': final.get('state'), 'error': final.get('error')})
    result = final.get('result') or {}
    check('byo-image-loop-ran', result.get('byo_image') is True,
          {'result': result})
    status, report = raw('/api/sessions/%s/files/report.md' % session['id'])
    check('byo-image-artifact', status == 200 and len(report or b'') > 0,
          {'status': status, 'bytes': len(report) if isinstance(report, bytes) else None})
    job_id = turn.get('job_id')
    status, task = req('GET', '/api/tasks/' + job_id)
    check('byo-image-runtime-version',
          (final.get('execution') or {}).get('version_id') == version['id'],
          {'execution': final.get('execution')})
    # Wait for release, then prove the BYO image Pod is gone.
    deadline = time.time() + 180
    released = False
    while time.time() < deadline:
        status, task = req('GET', '/api/tasks/' + job_id)
        if task.get('release_state') == 'RELEASED':
            released = True
            break
        time.sleep(2)
    pods_out = ''
    cleanup_deadline = time.time() + 120
    while released and time.time() < cleanup_deadline:
        pods = subprocess.run(
            ['kubectl', '-n', 'agentone-runtime', 'get', 'pods',
             '-l', 'agentone.io/kind=byo_image', '-o', 'name'],
            capture_output=True, text=True, check=False)
        pods_out = pods.stdout.strip()
        if not pods_out:
            break
        time.sleep(3)
    check('byo-image-runtime-released', released and not pods_out,
          {'release_state': task.get('release_state'), 'pods': pods_out})

    # Cooperative cancellation: the platform must signal the customer loop and
    # remove the Pod, not merely wait for the turn to finish.
    cancel_session = api('POST', '/api/deployments/%s/sessions' % deployment['id'],
                         {'title': 'byo-image-cancel'})
    api('POST', '/api/sessions/%s/files' % cancel_session['id'], {
        'name': 'data.csv', 'content_b64': base64.b64encode(CSV).decode()})
    cancel_turn = api('POST', '/api/sessions/%s/turns' % cancel_session['id'],
                      {'input': '请分析 data.csv 并写出 report.md。'})
    cancel_job = cancel_turn.get('job_id')
    deadline = time.time() + 120
    started = False
    while time.time() < deadline:
        status, task = req('GET', '/api/tasks/' + cancel_job)
        if task.get('state') == 'RUNNING':
            started = True
            break
        if task.get('state') in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
            break
        time.sleep(0.3)
    status, _ = req('POST', '/api/turns/%s/cancel' % cancel_turn['id'], {})
    check('byo-image-cancel-accepted', started and status == 200,
          {'started': started, 'status': status})
    cancelled = False
    deadline = time.time() + 60
    while time.time() < deadline:
        status, state = req('GET', '/api/turns/' + cancel_turn['id'])
        if state.get('state') == 'CANCELLED':
            cancelled = True
            break
        time.sleep(1)
    check('byo-image-cancel-state', cancelled, {'state': state.get('state')})
    cancel_pods = ''
    deadline = time.time() + 120
    while time.time() < deadline:
        gets = subprocess.run(
            ['kubectl', '-n', 'agentone-runtime', 'get', 'pods',
             '-l', 'agentone.io/job=' + cancel_job, '-o', 'name'],
            capture_output=True, text=True, check=False)
        cancel_pods = gets.stdout.strip()
        if not cancel_pods:
            break
        time.sleep(3)
    check('byo-image-cancel-cleanup', not cancel_pods, {'pods': cancel_pods})
    status, cancel_task = req('GET', '/api/tasks/' + cancel_job)
    check('byo-image-cancel-job', cancel_task.get('state') == 'CANCELLED',
          {'state': cancel_task.get('state')})

    result = {'ok': all(item['ok'] for item in steps), 'base': base,
              'image': IMAGE, 'digest': DIGEST,
              'version': version['id'], 'session': session['id'],
              'job': job_id, 'steps': steps}
    import os
    os.makedirs(os.path.dirname(args.evidence) or '.', exist_ok=True)
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
