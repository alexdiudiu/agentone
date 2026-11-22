#!/usr/bin/env python3
"""Batch B WP2 acceptance: Memory + Skills + Knowledge + fixed MCP through a BYO agent."""
import argparse
import json
import time
import urllib.error
import urllib.request
import uuid

SOURCE = r'''import json
def execute(context, call):
    put = call('memory.put', scope='session', key='greeting', value='hello')
    got = call('memory.get', scope='session', key='greeting')
    rev = got['item']['revision']
    upd = call('memory.put', scope='session', key='greeting', value='world',
               expected_revision=rev)
    longterm = call('memory.put', scope='long_term', key='style', value='concise')
    knowledge = call('knowledge.search', query='approval')
    mcp = call('mcp.call', tool='runtime_info', arguments={'kind': 'container'})
    return {
        'assistant_message': 'capabilities ok',
        'result': {'put': put, 'get': got, 'update': upd,
                   'longterm': longterm,
                   'knowledge': knowledge,
                   'mcp': mcp,
                   'skills': context.get('capabilities', {}).get('skills')},
        'workspace_commit': {'files': []},
        'checkpoint': {},
    }
'''


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file',
                    default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence',
                    default='evidence/batch-b/2026-11-21/wp2-acceptance.json')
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
    skill = api('POST', '/api/skills', {
        'name': 'analyst-' + suffix,
        'content': 'Use summarize_csv and cite exact facts. Never overwrite input files.'})
    skill_version = api('POST', '/api/skills/%s/publish' % skill['id'], {})
    knowledge = api('POST', '/api/knowledge', {
        'title': 'Approval policy',
        'content': 'Refunds require approval.\n\nVIP refunds require manager approval.'})
    check('skill-and-knowledge-created',
          bool(skill_version['id']) and bool(knowledge['version_id']),
          {'skill': skill['id'], 'knowledge': knowledge['id']})

    agent = api('POST', '/api/agents', {
        'name': 'wp2-agent-' + suffix, 'runtime_kind': 'container',
        'spec': {}})['id']
    capabilities = {
        'memory': {'session': True, 'long_term': True},
        'skill_version_ids': [skill_version['id']],
        'knowledge_version_ids': [knowledge['version_id']],
        'mcp': {'service': 'runtime-docs-v1',
                'tools': ['runtime_info', 'workspace_rules']},
    }
    api('POST', '/api/agents/%s/draft' % agent, {
        'mode': 'byo', 'runtime_kind': 'container', 'source': SOURCE,
        'capabilities': capabilities})
    draft = api('GET', '/api/agents/%s/draft' % agent)['draft']
    check('capabilities-frozen-in-draft',
          draft.get('capabilities', {}).get('skill_version_ids') ==
          [skill_version['id']], {'capabilities': draft.get('capabilities')})
    version = api('POST', '/api/agents/%s/versions' % agent, {})
    publication = api('POST', '/api/agents/%s/publications' % agent,
                      {'version_id': version['id']})
    deployment = api('POST', '/api/agents/%s/deployments' % agent, {
        'publication_id': publication['id'], 'name': 'wp2-service'})
    session = api('POST', '/api/deployments/%s/sessions' % deployment['id'],
                  {'title': 'wp2-session'})
    turn = api('POST', '/api/sessions/%s/turns' % session['id'],
               {'input': 'exercise capabilities'})
    deadline = time.time() + 900
    final = {}
    while time.time() < deadline:
        status, final = req('GET', '/api/turns/' + turn['id'])
        if final.get('state') in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
            break
        time.sleep(3)
    check('capability-turn-succeeded', final.get('state') == 'SUCCEEDED',
          {'state': final.get('state'), 'error': final.get('error')})
    result = final.get('result') or {}
    check('memory-session-cas', result.get('put', {}).get('revision') == 1 and
          result.get('get', {}).get('item', {}).get('value') == 'hello' and
          result.get('update', {}).get('revision') == 2,
          {'put': result.get('put'), 'get': result.get('get'),
           'update': result.get('update')})
    check('memory-long-term', result.get('longterm', {}).get('scope') == 'long_term',
          {'longterm': result.get('longterm')})
    hits = (result.get('knowledge') or {}).get('items') or []
    check('knowledge-search-with-citation', bool(hits) and
          bool(hits[0].get('citation_sha256')), {'hits': hits[:1]})
    mcp = result.get('mcp') or {}
    check('fixed-mcp-real-call',
          mcp.get('result', {}).get('kind') == 'container',
          {'mcp': mcp})
    skills = result.get('skills') or []
    check('skill-content-in-runtime-context', bool(skills) and
          'Never overwrite input files' in skills[0].get('content', ''),
          {'skills': [s.get('name') for s in skills]})
    check('execution-carries-version', (final.get('execution') or {}).get(
        'version_id') == version['id'],
        {'version': version['id'], 'execution': final.get('execution')})

    result = {'ok': all(item['ok'] for item in steps), 'base': base,
              'version': version['id'], 'deployment': deployment['id'],
              'session': session['id'], 'steps': steps}
    import os
    os.makedirs(os.path.dirname(args.evidence) or '.', exist_ok=True)
    with open(args.evidence, 'w') as fh:
        json.dump(result, fh, indent=2, ensure_ascii=False)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
