#!/usr/bin/env python3
"""Low-load, no-model baseline for the current v32 API.

Measures only what the public API exposes.  It does not pretend to separate
Cube create / first command / guest readiness when no timestamp exists.
"""
import argparse, json, statistics, time, urllib.request, urllib.error, uuid

SOURCE = ("def execute(context, call):\n"
          "    return {'assistant_message': 'baseline ok', 'result': {'baseline': True}, "
          "'workspace_commit': {'files': []}, 'checkpoint': {}}\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file', required=True)
    ap.add_argument('--runtime', default='cube')
    ap.add_argument('--samples', type=int, default=3)
    ap.add_argument('--evidence', default='evidence/performance/2026-11-22/baseline.json')
    args = ap.parse_args()
    token = json.load(open(args.token_file))[0]['token']
    base = args.base.rstrip('/')

    def req(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        r = urllib.request.Request(base + path, data=data, method=method,
                                   headers={'Content-Type': 'application/json',
                                            'Authorization': 'Bearer ' + token})
        try:
            with urllib.request.urlopen(r, timeout=120) as x:
                raw = x.read()
                return x.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            raw = e.read(1000)
            return e.code, {'error': raw.decode(errors='replace')}

    def api(method, path, body=None):
        s, d = req(method, path, body)
        if s >= 400:
            raise RuntimeError('%s %s -> %s %s' % (method, path, s, d))
        return d

    suffix = uuid.uuid4().hex[:8]
    agent = api('POST', '/api/agents', {'name': 'perf-' + suffix,
                                       'runtime_kind': args.runtime, 'spec': {}})['id']
    api('POST', '/api/agents/%s/draft' % agent, {
        'mode': 'byo', 'runtime_kind': args.runtime, 'source': SOURCE})
    version = api('POST', '/api/agents/%s/versions' % agent, {})
    publication = api('POST', '/api/agents/%s/publications' % agent,
                      {'version_id': version['id']})
    t0 = time.time()
    deployment = api('POST', '/api/agents/%s/deployments' % agent,
                     {'publication_id': publication['id'], 'name': 'perf-service'})
    session = api('POST', '/api/deployments/%s/sessions' % deployment['id'],
                  {'title': 'perf-session'})
    session_ms = (time.time() - t0) * 1000
    samples = []
    for i in range(args.samples):
        submitted = time.time()
        turn = api('POST', '/api/sessions/%s/turns' % session['id'],
                   {'input': 'baseline %d' % i})
        first_running = None
        while time.time() - submitted < 900:
            _, state = req('GET', '/api/turns/' + turn['id'])
            if first_running is None and state.get('state') == 'RUNNING':
                first_running = (time.time() - submitted) * 1000
            if state.get('state') in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
                total = (time.time() - submitted) * 1000
                samples.append({'state': state.get('state'),
                                'submit_to_running_ms': first_running,
                                'submit_to_terminal_ms': total,
                                'execution': state.get('execution')})
                break
            time.sleep(0.5)
        else:
            samples.append({'state': 'TIMEOUT'})
    def p(vals, q):
        vals = [v for v in vals if v is not None]
        if not vals: return None
        vals = sorted(vals)
        return vals[min(len(vals)-1, int(round((len(vals)-1)*q)))]
    ok = [s for s in samples if s['state'] == 'SUCCEEDED']
    result = {'ok': len(ok) == len(samples), 'base': base, 'runtime': args.runtime,
              'samples': samples, 'session_create_ms': session_ms,
              'p50_terminal_ms': p([s.get('submit_to_terminal_ms') for s in ok], .5),
              'p95_terminal_ms': p([s.get('submit_to_terminal_ms') for s in ok], .95),
              'gaps': ['Cube create / first command / Agent ready / first response are not separately timestamped by the public API',
                       'Use runtime/provider logs or add non-v32 instrumentation for phase-level baselines']}
    import os
    os.makedirs(os.path.dirname(args.evidence) or '.', exist_ok=True)
    json.dump(result, open(args.evidence, 'w'), indent=2)
    print(json.dumps(result, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
