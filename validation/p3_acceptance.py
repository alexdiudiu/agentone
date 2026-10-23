#!/usr/bin/env python3
"""P3 real VM API contract validation; never exports user tokens."""
import concurrent.futures
import json
import os
import platform
import subprocess
from pathlib import Path

import p1_acceptance as p1
import p2_acceptance as p2

RESULT = {'run': p1.RUN, 'checks': [], 'executions': []}
p1.RESULT = RESULT
api, check = p1.api, p1.check


def wait(eid, state=None):
    return p1.wait(eid, state, timeout=240)


def create(kind='vm', **args):
    return p1.create(runtime_kind=kind, **args)


def main():
    RESULT['revision'] = api('GET', '/health', uid=None)['revision']
    assert all(x['available'] for x in api('GET', '/api/v1/runtime-capabilities'))
    item = create()
    done = wait(item)
    assert done['state'] == 'SUCCEEDED', done
    assert (done['plan']['cpu'], done['plan']['memory_mb'], done['plan']['disk_gib']) == (1, 768, 4)
    evidence = [json.loads(x['detail']) for x in api('GET', f'/api/v1/executions/{item}/events') if x['kind'] == 'BACKEND_EVIDENCE'][0]
    assert evidence['cpu'] == 1 and evidence['configured_memory_mb'] == 768
    assert evidence['uid'] == 1000 and evidence['kernel'] != platform.release()
    assert [x[1] for x in evidence['interfaces']] == ['lo']
    RESULT['guest_evidence'] = evidence
    check('small_vm_real_guest_cpu_memory_identity_no_nic', evidence)
    expected = p2.files(item)
    for kind in ('container', 'microvm'):
        other = create(kind)
        assert wait(other)['state'] == 'SUCCEEDED'
        assert p2.files(other) == expected
    check('identical_artifact_bytes_across_all_three_backends')
    for suffix in ('', '/events', '/artifacts'):
        api('GET', f'/api/v1/executions/{item}{suffix}', uid='user-b', expected=404)
    api('POST', f'/api/v1/executions/{item}/cancel', uid='user-b', expected=404)
    for artifact in api('GET', f'/api/v1/executions/{item}/artifacts'):
        api('GET', f"/api/v1/artifacts/{artifact['id']}/download", uid='user-b', expected=404)
    check('vm_tenant_isolation')
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(lambda _: api('POST', '/api/v1/executions', {'runtime_kind': 'vm'}, key=p1.RUN+'vm-idem', expected=202), range(12)))
    ids = {x['id'] for x in values}
    assert len(ids) == 1
    duplicate = ids.pop()
    RESULT['executions'].append(duplicate)
    assert wait(duplicate)['state'] == 'SUCCEEDED'
    check('vm_concurrent_idempotency')
    running = create(startup_delay_seconds=30, timeout_seconds=60)
    wait(running, 'RUNNING')
    queued = create('container')
    assert api('GET', f'/api/v1/executions/{queued}')['state'] == 'QUEUED'
    active = [x for x in api('GET', '/api/v1/admin/runtime-leases', uid='admin') if x['state'] != 'RELEASED']
    assert len(active) == 1 and active[0]['provider'] == 'vm'
    api('POST', f'/api/v1/executions/{running}/cancel')
    assert wait(running)['state'] == 'CANCELED'
    assert wait(queued)['state'] == 'SUCCEEDED'
    check('shared_capacity_vm_cancel_unblocks_container')
    running = create('container', startup_delay_seconds=30, timeout_seconds=60)
    wait(running, 'RUNNING')
    queued = create()
    api('POST', f'/api/v1/executions/{queued}/cancel')
    assert not wait(queued)['leases']
    api('POST', f'/api/v1/executions/{running}/cancel')
    assert wait(running)['state'] == 'CANCELED'
    check('queued_vm_cancel_without_allocating_domain')
    timed = create(startup_delay_seconds=10, timeout_seconds=1)
    done = wait(timed)
    assert done['state'] == 'FAILED' and done['error'] == 'EXECUTION_TIMEOUT', done
    check('vm_timeout_releases_domain_and_disk')
    interrupted = create(startup_delay_seconds=30, timeout_seconds=60)
    wait(interrupted, 'RUNNING')
    config = p1.ROOT / 'deploy/p1/compose.yaml'
    args = ['docker', 'compose', '--env-file', str(config.parent / '.env'), '-f', str(config)]
    env = {k: v for k, v in os.environ.items() if k not in {'PROVIDER_IMAGE', 'PROVIDER_REVISION', 'DOCKER_GID'}}
    cid = subprocess.check_output(args + ['ps', '-q', 'worker'], text=True, env=env).strip()
    subprocess.run(['docker', 'kill', '--signal', 'KILL', cid], check=True, capture_output=True)
    subprocess.run(args + ['up', '-d', 'worker'], check=True, capture_output=True, env=env)
    done = wait(interrupted)
    assert done['state'] == 'FAILED' and done['error'] == 'WORKER_RESTARTED', done
    check('vm_worker_sigkill_persistent_lease_recovery')
    for _ in range(10):
        item = create()
        assert wait(item)['state'] == 'SUCCEEDED'
    check('ten_sequential_real_small_vm_executions')
    from provider.vm import VMAdapter
    assert not VMAdapter().list_managed()
    assert not list(Path('/var/lib/libvirt/images/agentone/instances').iterdir())
    assert all(x['state'] == 'RELEASED' for x in api('GET', '/api/v1/admin/runtime-leases', uid='admin'))
    check('all_leases_domains_and_overlay_directories_released')


if __name__ == '__main__':
    os.umask(0o077)
    try:
        main()
        RESULT['passed'] = True
    except Exception as error:
        RESULT['passed'] = False
        RESULT['error'] = str(error)
        raise
    finally:
        Path(os.environ.get('PROVIDER_ACCEPTANCE_OUTPUT', str(p1.ROOT / 'evidence/p3/api-acceptance.json'))).write_text(json.dumps(RESULT, ensure_ascii=False, indent=2)+'\n')
