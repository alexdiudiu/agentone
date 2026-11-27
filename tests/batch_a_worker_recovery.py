#!/usr/bin/env python3
"""Preview-only worker-termination product recovery drill.

Runs on a control node with kubectl access.  It creates a slow BYO turn
(no model call), waits until the runtime exists, deletes preview worker Pods, then
verifies the reconciler adopts the live runtime: the turn still succeeds, the
artifact is produced exactly once, usage is not duplicated, and the runtime is
released.

The test user token is read from a root-only JSON file (trial accounts) and is
never printed.  This script deletes worker Pods; do not run it while other
acceptance work is active.
"""
import argparse
import json
import subprocess
import time
import urllib.error
import urllib.request

PREVIEW_BASE = 'http://172.16.3.14:30091'
NAMESPACE = 'agentone-system'
PREVIEW_API = 'agentone-preview-api'
PREVIEW_WORKER = 'agentone-preview-worker'


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


LEDGER_CHECK = """
import json, sys
from agentone import config
from provider.task_ledger import Ledger

ledger = Ledger(config.DB_DSN)
if ledger.current_database() != 'agentone_preview':
    raise SystemExit('expected agentone_preview database')
job_id = sys.argv[1] if len(sys.argv) > 1 else None
with ledger._tx() as con:
    if job_id and not con.run("SELECT id FROM ledger_jobs WHERE id=:job", job=job_id):
        raise SystemExit('drill job is absent from the preview ledger')
    rows = con.run(
        "SELECT event FROM ledger_events WHERE job_id=:job AND event='recovery_adopted'",
        job=job_id) if job_id else []
print(json.dumps({'adopted': bool(rows)}))
"""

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
    ap.add_argument('--base', choices=[PREVIEW_BASE, 'http://172.16.3.16:30091'], default=PREVIEW_BASE)
    ap.add_argument('--image', required=True, help='expected preview image, including tag')
    ap.add_argument('--token-file', default='/root/agentone-phase1/trial-accounts.json')
    ap.add_argument('--evidence', required=True)
    ap.add_argument('--wait', type=int, default=300)
    args = ap.parse_args()

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    with open(args.token_file) as fh:
        token = json.load(fh)[0]['token']

    def api(method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(args.base.rstrip('/') + path, data=data,
                                     method=method,
                                     headers={'Content-Type': 'application/json',
                                              'Authorization': 'Bearer ' + token})
        try:
            with opener.open(req, timeout=60) as r:
                raw = r.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raise RuntimeError('HTTP %s %s %s' % (exc.code, path,
                                                  exc.read(500).decode(errors='replace')))

    def kubectl(*argv):
        return subprocess.run(['kubectl'] + list(argv), capture_output=True,
                              text=True, check=False, timeout=30)

    def kube_json(*argv):
        reply = kubectl('-n', NAMESPACE, *argv)
        if reply.returncode:
            raise RuntimeError('kubectl %s failed: %s' % (' '.join(argv), reply.stderr.strip()))
        return json.loads(reply.stdout)

    def owned_by(obj, kind, uid):
        return any(ref.get('controller') is True and ref['kind'] == kind
                   and ref['uid'] == uid
                   for ref in obj['metadata'].get('ownerReferences', []))

    def preview_pods(deployment_name, container_name):
        selector = 'app=' + deployment_name
        deployment = kube_json('get', 'deployment', deployment_name, '-o', 'json')
        if deployment['spec']['selector'].get('matchLabels') != {'app': deployment_name}:
            raise RuntimeError('unexpected selector for ' + deployment_name)
        uid = deployment['metadata']['uid']
        rs_uids = {rs['metadata']['uid']
                   for rs in kube_json('get', 'rs', '-l', selector, '-o', 'json')['items']
                   if owned_by(rs, 'Deployment', uid)}
        pods = kube_json('get', 'pod', '-l', selector, '-o', 'json')['items']
        if not pods:
            raise RuntimeError('no pods for ' + deployment_name)
        for pod in pods:
            if not any(owned_by(pod, 'ReplicaSet', rs_uid) for rs_uid in rs_uids):
                raise RuntimeError('unexpected pod owner for ' + pod['metadata']['name'])
            image = next((c['image'] for c in pod['spec']['containers']
                          if c['name'] == container_name), None)
            if image != args.image or pod['metadata'].get('deletionTimestamp'):
                raise RuntimeError('preview image mismatch or pod terminating')
        return sorted(pod['metadata']['name'] for pod in pods)

    def ledger_check(api_pod, job_id=None):
        argv = ['exec', api_pod, '-c', 'api', '--', 'python', '-c', LEDGER_CHECK]
        if job_id is not None:
            argv.append(job_id)
        return kube_json(*argv)

    def wait(fn, timeout, label, interval=2):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            last = fn()
            if last:
                return last
            time.sleep(interval)
        raise TimeoutError('%s (last=%r)' % (label, last))

    service = kube_json('get', 'service', PREVIEW_API, '-o', 'json')['spec']
    if (service.get('selector') != {'app': PREVIEW_API}
            or not any(port.get('nodePort') == 30091 for port in service['ports'])):
        raise RuntimeError('preview API Service selector or NodePort mismatch')
    api_pod = preview_pods(PREVIEW_API, 'api')[0]
    ledger_check(api_pod)
    preview_pods(PREVIEW_WORKER, 'worker')
    result = {'base': args.base, 'image': args.image}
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

    job = wait(lambda: (lambda j: j if j.get('state') == 'RUNNING'
                        and j.get('runtime_ref') else None)
               (api('GET', '/api/tasks/' + job_id)), args.wait, 'job RUNNING')
    ref = job.get('runtime_ref')
    wait(lambda: kubectl('-n', 'agentone-runtime', 'get', 'pod', ref).returncode == 0,
         args.wait, 'runtime pod exists')
    result['runtime_ref'] = ref
    result['job_before_kill'] = {'state': job.get('state'),
                                 'runtime_state': job.get('runtime_state'),
                                 'release_state': job.get('release_state')}

    ledger_check(api_pod, job_id)
    worker_pods = preview_pods(PREVIEW_WORKER, 'worker')
    killed = kubectl('-n', NAMESPACE, 'delete', 'pod', *worker_pods, '--wait=false')
    if killed.returncode:
        raise RuntimeError('preview worker deletion failed: ' + killed.stderr.strip())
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
    def runtime_gone():
        reply = kubectl('-n', 'agentone-runtime', 'get', 'pod', ref,
                        '--ignore-not-found', '-o', 'name')
        if reply.returncode:
            raise RuntimeError('runtime pod lookup failed: ' + reply.stderr.strip())
        return not reply.stdout.strip()

    gone = wait(runtime_gone, args.wait, 'runtime pod deleted')

    files_after = api('GET', '/api/sessions/%s/files' % session['id'])['items']
    usage_after = api('GET', '/api/usage')['totals']
    session_after = api('GET', '/api/sessions/' + session['id'])
    execution = (api('GET', '/api/turns/' + turn['id']).get('execution') or {})

    filename = 'slow-artifact.txt'
    paths = '/api/sessions/%s/files/%s' % (session['id'], filename)
    version_rows = api('GET', paths + '/versions')['items']

    def artifact_bytes(path):
        request = urllib.request.Request(args.base + path,
                                         headers={'Authorization': 'Bearer ' + token})
        with opener.open(request, timeout=60) as response:
            return response.read()

    artifact_body = artifact_bytes(paths)
    version_body = artifact_bytes(paths + '/versions/' + str(version_rows[0]['version']))

    before_names = {f['name'] for f in files_before}
    after_names = {f['name'] for f in files_after}
    checks = {
        'ledger_adopted': ledger_check(api_pod, job_id)['adopted'],
        'job_succeeded': final_job.get('state') == 'SUCCEEDED',
        'turn_succeeded': final_turn.get('state') == 'SUCCEEDED',
        'execution_succeeded': execution.get('state') == 'SUCCEEDED',
        'runtime_released': released.get('release_state') == 'RELEASED',
        'runtime_pod_gone': gone,
        'session_active': session_after.get('state') == 'ACTIVE',
        'artifact_current_and_historical_bytes_match':
            artifact_body == version_body == b'created-before-kill',
        'artifact_version_written_once': len(version_rows) == 1,
        'artifact_present_once': sum(1 for f in files_after
                                     if f['name'] == 'slow-artifact.txt') == 1,
        'only_expected_file_added': after_names - before_names == {'slow-artifact.txt'}
                                    and before_names <= after_names,
        'no_duplicate_turn_usage':
            usage_after.get('turn', 0) - usage_before.get('turn', 0) == 1,
        'no_model_calls': usage_after.get('model_call', 0) ==
                          usage_before.get('model_call', 0),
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
