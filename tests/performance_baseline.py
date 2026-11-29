#!/usr/bin/env python3
"""Low-load, no-model baseline for the current cluster API.

Retains public API timings and server phase events. Quantiles describe this
sample only, without a capacity or service-level claim.
"""
import argparse, datetime, json, math, statistics, time, urllib.request, urllib.error, uuid

SOURCE = ("def execute(context, call):\n"
          "    return {'assistant_message': 'baseline ok', 'result': {'baseline': True}, "
          "'workspace_commit': {'files': []}, 'checkpoint': {}}\n")



def phase_durations(events):
    first = {}
    for event in events:
        stage = event.get('stage')
        if stage not in first and event.get('at'):
            try:
                first[stage] = datetime.datetime.fromisoformat(event['at'])
            except (ValueError, TypeError):
                continue
    pairs = {
        'claimed_to_create_started_ms': ('claimed', 'runtime_create_started'),
        'recorded_runtime_create_ms': ('runtime_create_started', 'runtime_created'),
        'created_to_guest_contact_ms': ('runtime_created', 'guest_first_contact'),
        'guest_contact_to_workspace_ready_ms': ('guest_first_contact', 'workspace_ready'),
        'workspace_ready_to_finished_ms': ('workspace_ready', 'finished'),
    }
    result = {}
    for name, (start, end) in pairs.items():
        if start in first and end in first:
            result[name] = (first[end] - first[start]).total_seconds() * 1000
    return result

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default='http://172.16.3.14:30088')
    ap.add_argument('--token-file', required=True)
    ap.add_argument('--runtime', default='cube')
    ap.add_argument('--samples', type=int, default=3)
    ap.add_argument('--evidence', default='evidence/performance/2026-11-22/baseline.json')
    args = ap.parse_args()
    if args.samples < 1:
        ap.error("--samples must be positive")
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
    t0 = time.monotonic()
    deployment = api('POST', '/api/agents/%s/deployments' % agent,
                     {'publication_id': publication['id'], 'name': 'perf-service'})
    deployment_ms = (time.monotonic() - t0) * 1000
    t1 = time.monotonic()
    session = api('POST', '/api/deployments/%s/sessions' % deployment['id'],
                  {'title': 'perf-session'})
    session_ms = (time.monotonic() - t1) * 1000
    samples = []
    for i in range(args.samples):
        submitted = time.monotonic()
        turn = api('POST', '/api/sessions/%s/turns' % session['id'],
                   {'input': 'baseline %d' % i})
        first_running = None
        while time.monotonic() - submitted < 900:
            _, state = req('GET', '/api/turns/' + turn['id'])
            if first_running is None and state.get('state') == 'RUNNING':
                first_running = (time.monotonic() - submitted) * 1000
            if state.get('state') in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
                total = (time.monotonic() - submitted) * 1000
                job_id = state.get('job_id') or (state.get('execution') or {}).get('job_id')
                release_state = None
                if job_id:
                    release_deadline = time.monotonic() + 60
                    while time.monotonic() < release_deadline:
                        job_status, job = req('GET', '/api/tasks/' + job_id)
                        if job_status != 200:
                            break
                        release_state = job.get('release_state')
                        if job.get('state') in ('SUCCEEDED', 'FAILED', 'CANCELLED') and release_state in ('RELEASED', 'NONE'):
                            break
                        time.sleep(0.2)
                event_status, event_data = req('GET', '/api/tasks/' + job_id + '/events') if job_id else (0, {})
                samples.append({'state': state.get('state'),
                                'release_state': release_state,
                                'submit_to_running_ms': first_running,
                                'submit_to_terminal_ms': total,
                                'execution': state.get('execution'),
                                'job_id': job_id,
                                'events_status': event_status,
                                'events': event_data.get('items') or [],
                                'phases': phase_durations(event_data.get('items') or [])})
                break
            time.sleep(0.5)
        else:
            samples.append({'state': 'TIMEOUT'})
    ok = [s for s in samples if s['state'] == 'SUCCEEDED' and s.get('release_state') in ('RELEASED', 'NONE')]
    result = {'ok': len(ok) == len(samples), 'base': base, 'runtime': args.runtime,
              'observation': '%d low-load link observations; raw samples and recorded phase events' % args.samples,
              'resources': {'agent_id': agent, 'deployment_id': deployment['id'], 'session_id': session['id']},
              'deployment_create_ms': deployment_ms,
              'session_create_ms': session_ms,
              'samples': samples,
              'median_submit_to_terminal_ms': statistics.median(s['submit_to_terminal_ms'] for s in ok) if ok else None,
              'sample_p95_submit_to_terminal_ms': sorted(s['submit_to_terminal_ms'] for s in ok)[math.ceil(len(ok) * .95) - 1] if ok else None,
              'pool_hits': sum(bool(e.get('detail', {}).get('pool_hit')) for s in ok
                               for e in s['events'] if e.get('stage') == 'runtime_created'),
              'notes': ['Turn end-to-end includes queueing, execution, completion commit and client polling wait',
                        'Events distinguish creation request, runtime created, guest first API contact and workspace ready when emitted by the deployed version',
                        'Record cache conditions, image digest, pool configuration and hit fraction before comparing cohorts',
                        'Sample P95 is a low-load observation, not a capacity or service-level claim']}
    import os
    os.makedirs(os.path.dirname(args.evidence) or '.', exist_ok=True)
    json.dump(result, open(args.evidence, 'w'), indent=2)
    print(json.dumps(result, indent=2))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
