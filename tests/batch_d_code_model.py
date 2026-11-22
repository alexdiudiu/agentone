#!/usr/bin/env python3
"""WP3 code tool through the real standard Loop and real model."""
import argparse
import json
import time
import urllib.error
import urllib.request
import uuid

SYSTEM = (
    'You are a tool-using assistant. You MUST call the code_run tool exactly '
    'once with Python code that prints 6*7. Then call write_file to save '
    'report.md containing the tool output. Do not answer before using the tool.')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file',
                    default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence',
                    default='evidence/batch-b/2026-11-21/wp3-code-model.json')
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

    def raw(path):
        request = urllib.request.Request(
            base + path, headers={'Authorization': 'Bearer ' + token})
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read(4 * 1024 * 1024)

    steps = []
    def check(name, ok, detail=None):
        steps.append({'name': name, 'ok': bool(ok), 'detail': detail or {}})
        print('PASS' if ok else 'FAIL', name, detail or '')

    suffix = uuid.uuid4().hex[:8]
    agent = api('POST', '/api/agents', {
        'name': 'code-model-' + suffix, 'runtime_kind': 'container',
        'spec': {}})['id']
    api('POST', '/api/agents/%s/draft' % agent, {
        'mode': 'configured', 'runtime_kind': 'container',
        'system_prompt': SYSTEM, 'source': '',
        'capabilities': {'tools': {'code': True}}})
    draft = api('GET', '/api/agents/%s/draft' % agent)['draft']
    check('code-binding-frozen',
          (draft.get('capabilities', {}).get('tools') or {}).get('code') is True,
          {'tools': (draft.get('capabilities') or {}).get('tools')})
    version = api('POST', '/api/agents/%s/versions' % agent, {})
    publication = api('POST', '/api/agents/%s/publications' % agent,
                      {'version_id': version['id']})
    deployment = api('POST', '/api/agents/%s/deployments' % agent, {
        'publication_id': publication['id'], 'name': 'code-model-service'})
    session = api('POST', '/api/deployments/%s/sessions' % deployment['id'],
                  {'title': 'code-model-session'})
    turn = api('POST', '/api/sessions/%s/turns' % session['id'], {
        'input': 'Use code_run to compute 6*7, then save report.md.'})
    deadline = time.time() + 900
    final = {}
    while time.time() < deadline:
        status, final = req('GET', '/api/turns/' + turn['id'])
        if final.get('state') in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
            break
        time.sleep(3)
    check('real-model-turn-succeeded', final.get('state') == 'SUCCEEDED',
          {'state': final.get('state'), 'error': final.get('error')})
    result = final.get('result') or {}
    events = result.get('tool_events') or []
    names = [event.get('name') for event in events if event.get('status') == 'OK']
    check('real-model-called-code-run', 'code_run' in names, {'events': events})
    check('real-model-wrote-report', 'write_file' in names, {'events': events})
    report = b''
    try:
        report = raw('/api/sessions/%s/files/report.md' % session['id'])
    except Exception:
        pass
    check('code-tool-report-artifact',
          b'42' in report, {'bytes': len(report),
                            'head': report[:200].decode(errors='replace')})
    check('execution-pinned-version',
          (final.get('execution') or {}).get('version_id') == version['id'],
          {'execution': final.get('execution')})

    status, listing = req('GET', '/api/tasks')
    tool_jobs = [item for item in listing.get('items') or []
                 if item.get('kind') == 'code_tool'
                 and item.get('agent_id') == agent]
    tool_job = tool_jobs[0] if tool_jobs else None
    detail = {}
    if tool_job:
        status, detail = req('GET', '/api/tasks/' + tool_job['id'])
    check('code-tool-job-evidence',
          bool(tool_job) and detail.get('state') == 'SUCCEEDED'
          and detail.get('exit_code') == 0
          and '42' in str((detail.get('result') or {}).get('stdout') or ''),
          {'job': tool_job, 'task': detail})

    result = {'ok': all(item['ok'] for item in steps), 'base': base,
              'agent': agent, 'version': version['id'],
              'session': session['id'], 'turn': turn['id'],
              'steps': steps}
    import os
    os.makedirs(os.path.dirname(args.evidence) or '.', exist_ok=True)
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
