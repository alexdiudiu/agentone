"""Authorized single-container offline quarantine; never restore/delete SQL data.

Private material stays on the server. Run once; fail closed on scope changes.
"""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import time
import urllib.request

BACKUP = Path('/opt/agent-one-lab/recovery/cube-mysql-20261027-033426')
GHOST = 'efe8fed344799f2950245a1608373e305c98cd10081033c750fb7737d4ca6d5c'
VOLUME = 'support_cube-sandbox-mysql-data'
NAMES = {'cube-sandbox-minio', 'cube-egress', 'cube-lifecycle-manager', 'cube-proxy',
         'cube-proxy-coredns', 'cube-sandbox-redis', 'agentone-provider-lab-worker-1',
         'agentone-provider-lab-api-1', 'agentone-console-lab-console-1'}
CUBE_UNITS = ['cube-sandbox-mysql', 'cube-sandbox-cubemaster',
              'cube-sandbox-cube-templatecenter', 'cube-sandbox-cube-api', 'cube-sandbox-cubeops']


def run(args, timeout=30):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout)


def ensure(value, reason):
    if not value:
        raise RuntimeError(reason)


def inspect(name):
    return json.loads(run(['docker', 'inspect', name]).stdout)[0]


def emit(step):
    print(json.dumps({'step': step}), flush=True)


def restore(snapshot):
    deadline = time.monotonic() + 100
    statuses = {}
    while time.monotonic() < deadline:
        for saved in snapshot:
            name = saved['name']
            try:
                item = inspect(name)
                ensure(item['Image'] == saved['image_id'], 'original_image_changed')
                if not item['State']['Running']:
                    subprocess.run(['docker', 'start', name], capture_output=True, timeout=15)
                statuses[name] = {'running': inspect(name)['State']['Running']}
            except Exception as error:
                statuses[name] = {'running': False, 'error_type': type(error).__name__}
        if all(x['running'] for x in statuses.values()):
            break
        time.sleep(3)
    return statuses


def main():
    os.umask(0o077)
    report = {'scope': 'user-authorized full recovery; single MySQL metadata quarantine',
              'passed': False, 'sql_data_restore_attempted': False}
    old = json.loads((BACKUP / 'PUBLIC-RESULT.json').read_text())
    archive = BACKUP / 'mysql-volume.tar'
    ensure(archive.stat().st_size == old['backup_bytes'], 'cold_backup_size_changed')
    digest = hashlib.sha256()
    with archive.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    ensure(digest.hexdigest() == old['backup_sha256'], 'cold_backup_digest_changed')
    report['cold_backup_verified'] = True
    with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro', uri=True) as con:
        ensure(con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0] == 0, 'active_executions')
        ensure(con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0] == 0, 'unreleased_leases')
    root = Path(run(['docker', 'info', '--format', '{{.DockerRootDir}}']).stdout.strip())
    source = root / 'containers' / GHOST
    config = json.loads((source / 'config.v2.json').read_text())
    ensure(config['ID'] == GHOST and config['Name'] == '/cube-sandbox-mysql', 'ghost_identity_changed')
    ensure(subprocess.run(['docker', 'inspect', GHOST], capture_output=True).returncode != 0, 'ghost_became_inspectable')
    mounts = list(config.get('MountPoints', {}).values())
    ensure(len(mounts) == 1 and mounts[0].get('Name') == VOLUME and mounts[0].get('Destination') == '/var/lib/mysql', 'unexpected_mysql_mount')
    original_image = config['Image']
    run(['docker', 'image', 'inspect', original_image])
    volume = json.loads(run(['docker', 'volume', 'inspect', VOLUME]).stdout)[0]
    data = Path(volume['Mountpoint'])
    ensure(all((data / name).exists() for name in ['mysql', 'auto.cnf', 'ibdata1']), 'data_markers_missing')
    ensure(not run(['docker', 'ps', '-q', '--filter', 'volume=' + VOLUME]).stdout.strip(), 'volume_in_use')
    snapshot = []
    for ref in run(['docker', 'ps', '-q']).stdout.split():
        item = inspect(ref)
        name = item['Name'].lstrip('/')
        ensure(name in NAMES, 'unexpected_running_container')
        snapshot.append({'name': name, 'image_id': item['Image']})
    ensure({x['name'] for x in snapshot} == NAMES, 'original_container_missing')
    folder = BACKUP / 'mysql-object-repair'
    folder.mkdir(mode=0o700)
    ensure(source.stat().st_dev == folder.stat().st_dev, 'quarantine_crosses_filesystem')
    (folder / 'container-snapshot.json').write_text(json.dumps(snapshot, indent=2))
    run(['tar', '--one-file-system', '--numeric-owner', '-cpf', str(folder / 'ghost-metadata.tar'), '-C', str(source.parent), GHOST])
    # Copy service inputs opaquely; never include contents in public reports.
    for path in [Path('/usr/local/services/cubetoolbox/support/docker-compose.yaml'),
                 Path('/usr/local/services/cubetoolbox/.one-click.env')]:
        if path.is_file():
            (folder / path.name).write_bytes(path.read_bytes())
    report['original_mysql_image_id'] = original_image
    quarantine = folder / 'quarantined-container'
    isolated = False
    mysql_started = False
    stage = 'preflight'
    try:
        stage = 'stop_services'
        emit(stage)
        run(['systemctl', 'stop'] + CUBE_UNITS, timeout=90)
        run(['docker', 'stop', '--time', '15', 'agentone-provider-lab-worker-1'], timeout=30)
        stage = 'offline_quarantine'
        run(['systemctl', 'stop', 'docker.service', 'docker.socket'], timeout=120)
        ensure(subprocess.run(['pgrep', '-x', 'dockerd'], capture_output=True).returncode == 1, 'dockerd_still_running')
        ensure(not quarantine.exists(), 'quarantine_exists')
        source.rename(quarantine)
        isolated = True
        report['single_metadata_directory_quarantined'] = True
        emit('quarantined_single_mysql_container_metadata')
        stage = 'restore_original_containers'
        run(['systemctl', 'start', 'docker.socket', 'docker.service'], timeout=120)
        report['restored_containers'] = restore(snapshot)
        ensure(all(x['running'] for x in report['restored_containers'].values()), 'original_container_restore_failed')
        ensure(GHOST not in run(['docker', 'ps', '-aq', '--no-trunc']).stdout.split(), 'ghost_still_listed')
        report['ghost_removed_from_docker_view'] = True
        stage = 'original_mysql_service'
        emit(stage)
        run(['systemctl', 'reset-failed', 'cube-sandbox-mysql'])
        run(['systemctl', 'start', '--no-block', 'cube-sandbox-mysql'])
        mysql_started = True
        deadline = time.monotonic() + 180
        mysql = None
        while time.monotonic() < deadline:
            try:
                mysql = inspect('cube-sandbox-mysql')
                ensure(mysql['Image'] == original_image, 'mysql_image_changed')
                ensure(any(x.get('Name') == VOLUME and x.get('Destination') == '/var/lib/mysql' for x in mysql['Mounts']), 'mysql_volume_changed')
                if mysql['State'].get('Health', {}).get('Status') == 'healthy':
                    break
            except subprocess.CalledProcessError:
                pass
            time.sleep(2)
        ensure(mysql and mysql['State'].get('Health', {}).get('Status') == 'healthy', 'mysql_not_healthy')
        report['mysql_healthy'] = True
        report['original_volume_and_image_verified'] = True
        stage = 'cube_services_and_template'
        emit(stage)
        run(['systemctl', 'start', '--no-block'] + CUBE_UNITS[1:])
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        template = None
        deadline = time.monotonic() + 150
        while time.monotonic() < deadline:
            try:
                with opener.open('http://127.0.0.1:3000/templates/tpl-89d2341fdf174a0bb6897b13', timeout=3) as response:
                    template = json.load(response)
                if template.get('status') == 'READY' and template.get('replicas') and all(x.get('status') == 'READY' for x in template['replicas']):
                    break
            except Exception:
                pass
            time.sleep(2)
        ensure(template and template.get('status') == 'READY', 'template_not_ready')
        ensure(template.get('createRequest', {}).get('annotations', {}).get('cube.master.template.spec_fingerprint') == '98f409dec64d4e7e43c4ff3fe79876360d9e0fa009e26c9c994d900a55264039', 'template_fingerprint_changed')
        report['template'] = {'status': template['status'], 'fingerprint_matches': True,
                              'replicas_ready': bool(template.get('replicas')) and all(x.get('status') == 'READY' for x in template['replicas'])}
        report['passed'] = report['template']['replicas_ready']
    except Exception as error:
        report.update(error_type=type(error).__name__, failed_stage=stage)
        # Before any replacement DB start, put the exact metadata back on failure.
        # Once MySQL may have written, never overwrite data or auto-restore an archive.
        if isolated and not mysql_started:
            run(['systemctl', 'stop', 'docker.service', 'docker.socket'], timeout=120)
            ensure(subprocess.run(['pgrep', '-x', 'dockerd'], capture_output=True).returncode == 1, 'rollback_dockerd_running')
            ensure(not source.exists(), 'rollback_source_exists')
            quarantine.rename(source)
            report['metadata_rolled_back'] = True
    finally:
        subprocess.run(['systemctl', 'start', 'docker.socket', 'docker.service'], capture_output=True, timeout=120)
        report['final_restoration'] = restore(snapshot)
        report['services'] = {name: subprocess.run(['systemctl', 'is-active', name], capture_output=True, text=True).stdout.strip()
                              for name in ['docker', 'agentone-provider-lab', 'agentone-console-lab', 'agentone-vm-broker'] + CUBE_UNITS}
        (folder / 'PUBLIC-RESULT.json').write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report), flush=True)
    raise SystemExit(not report['passed'])


if __name__ == '__main__':
    main()
