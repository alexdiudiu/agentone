"""Real fixed workloads in a disposable registry/DB. No models or user code."""
import argparse
import hashlib
import json
import os
import secrets
import threading
import time
from pathlib import Path

from provider.adapter import DockerAdapter
from provider.cube import CubeAdapter
from provider.db import Conflict, Store
from provider.health_monitor import HealthMonitor
from provider.infra_configuration import catalog
from provider.infra_control import InfraControl
from provider.planner import PlanningError
from provider.vm import VMAdapter
from provider.worker import Worker


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--recover', action='store_true')
    args = parser.parse_args()
    root = Path(os.environ['PROVIDER_DATA'])
    store = Store(root)
    store.init()
    adapters = {'container': DockerAdapter(), 'microvm': CubeAdapter(root), 'vm': VMAdapter()}
    worker = Worker(store, adapters, Path(__file__).parent / 'p0/workload')
    if args.recover:
        worker.recover()
        assert not store.query("SELECT * FROM runtime_leases WHERE state!='RELEASED'")
        assert all(not adapter.list_managed() for adapter in adapters.values())
        (root / 'recovery-result.json').write_text(json.dumps({'passed': True, 'separate_process': True,
            'recovered_executions': store.query("SELECT count(*) n FROM infra_executions WHERE error='WORKER_RESTARTED'")[0]['n'],
            'unreleased_leases': 0, 'managed_instances': 0}) + '\n')
        return

    owner = 'v03-check-' + secrets.token_hex(5)
    store.seed_users({owner: {'role': 'user', 'token': secrets.token_urlsafe(32), 'grants': ['platform:manage']}})
    registry = InfraControl(store)
    provider = registry.create_provider(owner, {'name': 'Rehearsal', 'adapter': 'local-sandbox-v1',
        'config_ref': 'local-lab', 'runtime_kinds': ['container', 'microvm', 'vm']}, 'register')

    def action(name):
        p = registry.get_provider(owner, provider['id'])
        return registry.provider_action(owner, p['id'], {'action': name, 'expected_revision': p['revision']}, name + str(p['revision']))

    p = action('verify')
    assert p['health'] == 'HEALTHY', 'Candidate probes failed'
    for profile in catalog()['profiles']:
        template = registry.create_template(owner, provider['id'], profile, 'template-' + profile['runtime_kind'])
        registry.template_action(owner, template['id'], {'action': 'verify', 'expected_revision': 0}, 'verify-' + template['id'])
    action('enable')
    with store.tx() as con:
        con.execute('UPDATE infra_registry_control SET checked_at=? WHERE resource_id=?', (time.time()-301, provider['id']))
    monitor = HealthMonitor(store)
    monitor.start()
    deadline = time.monotonic() + 90
    while registry.get_provider(owner, provider['id'])['checked_at'] < time.time()-120:
        assert time.monotonic() < deadline, 'Background health refresh did not finish'
        time.sleep(.2)
    results = []
    try:
        for kind in ('container', 'microvm', 'vm'):
            request = {'task_kind': 'csv_summary', 'runtime_kind': kind, 'timeout_seconds': 120,
                       'startup_delay_seconds': 20 if kind == 'container' else 0}
            eid = store.submit(owner, request, 'real-' + kind)
            queued = store.submit(owner, request, 'queued-during-drain') if kind == 'container' else None
            execution, lease = store.admit()
            assert execution['id'] == eid
            pinned = json.loads(execution['request_json'])['_plan']
            assert pinned['registry_provider_id'] == provider['id'] and pinned['registry_template_id']
            if kind == 'container':
                thread = threading.Thread(target=worker.run_one, args=(execution, lease))
                thread.start()
                deadline = time.monotonic() + 30
                while store.query('SELECT state FROM infra_executions WHERE id=?', (eid,))[0]['state'] not in ('RUNNING', 'FAILED', 'SUCCEEDED'):
                    assert time.monotonic() < deadline
                    time.sleep(.05)
                assert store.query('SELECT state FROM infra_executions WHERE id=?', (eid,))[0]['state'] == 'RUNNING'
                action('drain')
                try:
                    store.submit(owner, request, 'must-not-admit')
                    raise AssertionError('Drain accepted a new execution')
                except PlanningError:
                    pass
                assert store.admit() is None
                assert store.query('SELECT error FROM infra_executions WHERE id=?', (queued,))[0]['error'] == 'INFRASTRUCTURE_UNAVAILABLE'
                try:
                    action('disable')
                    raise AssertionError('Disabled with a live lease')
                except Conflict:
                    pass
                thread.join(150)
                assert not thread.is_alive()
                action('disable')
                action('verify')
                action('enable')
            else:
                worker.run_one(execution, lease)
            state = store.query('SELECT state,error FROM infra_executions WHERE id=?', (eid,))[0]
            assert state['state'] == 'SUCCEEDED', kind + ' workload failed: ' + str(state['error'])
            artifacts = store.query('SELECT name,path,sha256 FROM artifacts WHERE execution_id=?', (eid,))
            summary = next(x for x in artifacts if x['name'] == 'summary.json')
            assert json.loads((root / summary['path']).read_text()) == json.loads((Path(__file__).parent / 'p0/workload/expected.json').read_text())
            assert not store.query("SELECT * FROM runtime_leases WHERE execution_id=? AND state!='RELEASED'", (eid,))
            results.append({'runtime_kind': kind, 'state': state['state'], 'registry_pinned': True,
                            'artifacts': {x['name']: x['sha256'] for x in artifacts}, 'lease_released': True})
        assert len({r['artifacts']['summary.json'] for r in results}) == 1
        action('drain')
        action('disable')
        action('verify')
        action('enable')
    finally:
        monitor.stop()
    # Leave a genuine running container lease for a new process to recover.
    eid = store.submit(owner, {'task_kind': 'csv_summary', 'runtime_kind': 'container', 'timeout_seconds': 30,
                             'startup_delay_seconds': 0}, 'recovery-intent')
    _, lease = store.admit()
    instance = adapters['container'].create(lease)
    store.set_lease(lease['id'], 'READY', instance.id)
    instance.start()
    store.transition(eid, 'RUNNING')
    store.job(eid, 'RUNNING')
    report = {'passed': True, 'runtime_results': results, 'background_health_refresh': True,
              'drain_rejects_new_and_queued': True, 'live_lease_blocks_disable': True,
              'recovery_instance_left_intentionally': True, 'models_called': 0}
    (root / 'runtime-result.json').write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    main()
