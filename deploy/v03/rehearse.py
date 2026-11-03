"""Server-only candidate rehearsal. All private copies/logs remain root-only."""
import fcntl
import argparse
import json
import os
from pathlib import Path
import secrets
import signal
import shutil
import sqlite3
import subprocess
import sys
import threading
import time


def run(args, **kwargs):
    return subprocess.run(args, check=True, text=True, **kwargs)


def production_idle():
    with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro', uri=True) as con:
        assert con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0] == 0, 'Production has active or queued work'
        assert con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0] == 0, 'Production has reserved resources'
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='capability_resource_leases'").fetchone():
            assert con.execute("SELECT count(*) FROM capability_resource_leases WHERE state!='RELEASED'").fetchone()[0] == 0, 'Production has reserved capability resources'


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--harness',action='store_true');parser.add_argument('--harness-native',action='store_true');parser.add_argument('--harness-model-only',action='store_true');parser.add_argument('--browser-agent',action='store_true');parser.add_argument('--browser-composite',action='store_true');parser.add_argument('--browser-public-agent',action='store_true');parser.add_argument('--browser-security',action='store_true');parser.add_argument('--browser-policy-agent',action='store_true');parser.add_argument('--browser-standard',action='store_true');parser.add_argument('--code-agent',action='store_true');parser.add_argument('--remote-mcp-agent',action='store_true');parser.add_argument('--combined-standard',action='store_true');parser.add_argument('--combined-faults',action='store_true');parser.add_argument('--long-memory-agent',action='store_true');args=parser.parse_args()
    if args.long_memory_agent and any(vars(args)[k] for k in vars(args) if k!='long_memory_agent'):parser.error('Long-term Memory mode cannot combine modes or mount models')
    if args.combined_faults and any(vars(args)[k] for k in vars(args) if k!='combined_faults'):parser.error('Combined faults cannot mount models or combine modes')
    combined_mode=args.combined_standard or args.combined_faults
    if args.combined_standard and any(vars(args)[k] for k in vars(args) if k!='combined_standard'):parser.error('Combined standard is a separate bounded model mode')
    if args.browser_standard:args.browser_policy_agent=True
    if args.browser_policy_agent:args.browser_public_agent=True
    if args.browser_public_agent:args.browser_agent=True
    if args.browser_security:args.browser_composite=True
    if (args.browser_agent or args.browser_composite) and (args.harness or args.harness_native or args.harness_model_only):parser.error('Browser mode cannot mount model configuration')
    if args.code_agent and any([args.browser_agent,args.browser_composite,args.harness,args.harness_native,args.harness_model_only]):parser.error('Code mode is isolated and cannot mount models')
    if args.remote_mcp_agent and any([args.code_agent,args.browser_agent,args.browser_composite,args.harness,args.harness_native,args.harness_model_only]):parser.error('Remote MCP mode cannot combine with other modes or mount models')
    browser_mode=args.browser_agent or args.browser_composite or combined_mode
    browser_module='validation.v03_candidate_combined_faults' if args.combined_faults else 'validation.v03_candidate_combined' if args.combined_standard else 'validation.v03_candidate_standard_browser' if args.browser_standard else 'validation.v03_candidate_browser_security' if args.browser_security else 'validation.v03_candidate_composite' if args.browser_composite else 'validation.v03_candidate_browser_agent'
    browser_extra=[] if args.browser_standard else ['--policy'] if args.browser_policy_agent else ['--public'] if args.browser_public_agent else []
    if args.harness_native or args.harness_model_only:args.harness=True
    os.umask(0o077)
    def interrupted(signum, frame):
        raise RuntimeError('Rehearsal interrupted')
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, interrupted)
    source = Path(__file__).resolve().parents[2]
    report = {'scope': 'isolated migration and real fixed workloads; no model calls or production cutover',
              'production_database_opened_read_only': True, 'production_worker_resumed': False}
    if args.harness:
        report['scope']='isolated Harness Agent execution; one standard turn with at most six existing-connection model calls; no production cutover'
    if args.harness_native:
        report['scope']='isolated BYO native Harness and Workspace isolation only; no model configuration mounted or model requests; no production cutover'
    if args.browser_agent:report['scope']='isolated real VM Agent/offline Browser chain; no model mount or external navigation; no production cutover'
    if args.browser_composite:report['scope']='isolated composite Chromium/CONNECT/network leases; fixed example.com only; no models or production cutover'
    if args.browser_public_agent:report['scope']='isolated real VM Agent/public composite Browser gateway; no models or production cutover'
    if args.browser_policy_agent:report['scope']='isolated immutable Browser policy -> real VM Agent/URL gateway -> public Chromium; no model calls'
    if args.browser_security:report['scope']='candidate HTTPS fixture with temporary test CA; redirects/subresources; no public-IP-policy substitution'
    if args.browser_standard:report['scope']='one real standard VM Browser turn; existing supplier at most six calls; no production cutover'
    if args.code_agent:report['scope']='isolated real VM BYO/code child/Memory/Workspace; normal, timeout and cancel; no models or production cutover'
    if args.combined_standard:report['scope']='one real standard VM turn combining Browser/code/TLS MCP/Memory/Workspace; at most six existing supplier calls; no production cutover'
    if args.combined_faults:report['scope']='isolated real VM/Browser/code/TLS MCP cancellation and hard Worker interruption; no model mount/calls or production cutover'
    if args.long_memory_agent:report['scope']='isolated six real VM long-term Memory SDK tasks; migration copy, cross-conversation, failed/canceled writes and revocation; no models or production cutover'
    if args.remote_mcp_agent:report['scope']='isolated real VM BYO/fixed TLS MCP/Memory/Workspace; unknown and cancellation; no models or production cutover'
    worker_name = 'agentone-provider-lab-worker-1'
    with open('/run/agentone-v03-rehearsal.lock', 'w') as lock, open('/run/agentone-v02-rehearsal.lock', 'a') as legacy_lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(legacy_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        production_idle()
        if combined_mode:
            assert (os.cpu_count() or 0)>=4, 'Combined candidate requires four physical CPU slots'
            mem_available=int(Path('/proc/meminfo').read_text().split('MemAvailable:',1)[1].split()[0])*1024
            assert mem_available>3*1024**3, 'Insufficient memory headroom for combined candidate'
        assert shutil.disk_usage('/opt/agent-one-lab').free > 2 * 1024**3
        state = json.loads(run(['docker', 'inspect', '--format', '{{json .State}}', worker_name], capture_output=True).stdout)
        assert state['Running'] and not state['Paused'], 'Worker is not available for an isolated rehearsal'
        image = run(['docker', 'inspect', '--format', '{{.Image}}', worker_name], capture_output=True).stdout.strip()
        directory = Path('/opt/agent-one-lab/rehearsals') / ('v31b3-' + time.strftime('%Y%m%d-%H%M%S') + '-' + secrets.token_hex(3))
        directory.mkdir(parents=True, mode=0o700)
        report['server_private_directory'] = str(directory)
        report['dependency_image_id'] = image
        migration, data = directory / 'migration', directory / 'candidate-data'
        for folder in [migration, data]:
            folder.mkdir(mode=0o700)
            os.chown(folder, 10001, 10001)
        if args.browser_security or args.remote_mcp_agent or combined_mode:
            pki=data/('remote-pki' if args.remote_mcp_agent or combined_mode else 'fixture-pki');pki.mkdir(mode=0o700)
            with (directory/'fixture-pki.log').open('w') as log:
                def openssl(*arguments):run(['openssl',*arguments],stdout=log,stderr=subprocess.STDOUT,timeout=30)
                openssl('req','-x509','-newkey','rsa:2048','-nodes','-keyout',str(pki/'ca.key'),'-out',str(pki/'ca.pem'),'-days','1','-subj','/CN=AgentOne Candidate CA','-addext','basicConstraints=critical,CA:TRUE')
                openssl('req','-newkey','rsa:2048','-nodes','-keyout',str(pki/'server.key'),'-out',str(pki/'server.csr'),'-subj','/CN=fixture.agentone.test')
                (pki/'extensions').write_text(('subjectAltName=IP:127.0.0.1\n' if args.remote_mcp_agent or combined_mode else 'subjectAltName=DNS:fixture.agentone.test\n')+'basicConstraints=critical,CA:FALSE\nextendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature,keyEncipherment\n')
                openssl('x509','-req','-in',str(pki/'server.csr'),'-CA',str(pki/'ca.pem'),'-CAkey',str(pki/'ca.key'),'-CAcreateserial','-out',str(pki/'server.pem'),'-days','1','-extfile',str(pki/'extensions'))
            os.chown(pki,10001,10001)
            for path in pki.iterdir():os.chown(path,10001,10001);path.chmod(0o600)
        socket_dir = directory / 'broker'
        socket_dir.mkdir(mode=0o750)
        os.chown(socket_dir, 0, 10001)
        socket_dir.chmod(0o750)  # Override the enclosing root-only umask for Worker traversal.
        paused, server, thread = False, None, None
        clean = True
        browser_policy_loaded = False
        socket_gid = os.stat('/var/run/docker.sock').st_gid
        base = ['docker', 'run', '--rm', '--network', 'host', '--read-only', '--workdir', '/candidate', '--user', '10001:10001',
                '--group-add', str(socket_gid), '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
                '--memory', '256m', '--cpus', '1', '--pids-limit', '96', '--tmpfs', '/tmp:size=32m',
                '-e', 'PYTHONPATH=/candidate', '-e', 'PROVIDER_DATA=/data',
                '--mount', 'type=bind,src=' + str(source) + ',dst=/candidate,readonly']

        def candidate(module, folder, label, *module_args):
            container_name = directory.name + '-' + label
            command = base + ['--name', container_name, '--mount', 'type=bind,src=' + str(folder) + ',dst=/data']
            if folder == data:
                if combined_mode:command += ['-e','PROVIDER_CPU_BUDGET=4']
                command += ['--mount', 'type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,readonly',
                            '--mount', 'type=bind,src=' + str(socket_dir) + ',dst=/run/agentone-vm,readonly']
                if args.combined_standard or args.browser_standard or args.harness and not args.harness_native:
                    command += ['--mount','type=bind,src=/etc/agent-one-lab/model.json,dst=/run/secrets/model.json,readonly']
            with (directory / (label + '.log')).open('w') as log:
                try:
                    run(command + [image, 'python', '-m', module, *module_args], stdout=log, stderr=subprocess.STDOUT, timeout=650)
                except BaseException:
                    subprocess.run(['docker', 'rm', '-f', container_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    raise

        try:
            run(['docker', 'pause', worker_name], capture_output=True)
            paused = True
            if browser_mode:
                assert 'agentone-browser-v1 ' not in Path('/sys/kernel/security/apparmor/profiles').read_text()
                run(['apparmor_parser','-a',str(source/'deploy/v03/browser.apparmor')],capture_output=True)
                browser_policy_loaded=True
            production_idle()
            report['production_worker_temporarily_paused'] = True
            from vm_broker import __main__ as broker
            from vm_broker.manager import Manager
            broker.manager = Manager()
            assert broker.manager.list_managed() == [], 'Existing VM instances prevent rehearsal'
            server = broker.Server(str(socket_dir / 'broker.sock'), broker.Handler)
            os.chown(socket_dir / 'broker.sock', 0, 10001)
            (socket_dir / 'broker.sock').chmod(0o660)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro', uri=True) as live, sqlite3.connect(migration / 'provider.sqlite3') as copy:
                live.backup(copy)
                assert copy.execute('PRAGMA quick_check').fetchone()[0] == 'ok'
            os.chown(migration / 'provider.sqlite3', 10001, 10001)
            artifacts = Path('/var/lib/agent-one-lab/artifacts')
            if artifacts.exists():
                shutil.copytree(artifacts, migration / 'artifacts', symlinks=True)
            for path in migration.rglob('*'):
                os.chown(path, 10001, 10001, follow_symlinks=False)
            candidate('validation.v03_candidate_migration', migration, 'migration')
            report['migration'] = json.loads((migration / 'migration-result.json').read_text())
            # Preflight real adapters under the same non-root identity as Worker.
            with (directory / 'preflight.log').open('w') as log:
                probe_kinds=['container'] if args.browser_composite else ['container','vm'] if args.browser_agent or args.code_agent or args.remote_mcp_agent or args.long_memory_agent or combined_mode else ['container','microvm','vm']
                report['preflight_runtime_kinds']=probe_kinds
                command = base + ['--mount', 'type=bind,src=' + str(data) + ',dst=/data',
                                 '--mount', 'type=bind,src=/var/run/docker.sock,dst=/var/run/docker.sock,readonly',
                                 '--mount', 'type=bind,src=' + str(socket_dir) + ',dst=/run/agentone-vm,readonly',
                                 image, 'python', '-c', "from provider.infra_configuration import LocalProbe; r=LocalProbe('/data')("+repr(probe_kinds)+");assert all(x.get('ok') and x['managed_instances']==0 for x in r.values()),str(r)"]
                run(command, stdout=log, stderr=subprocess.STDOUT, timeout=90)
            if args.long_memory_agent:
                candidate('validation.v03_candidate_long_memory',data,'long-memory-agent')
                report['long_memory']=json.loads((data/'long-memory-result.json').read_text())
            elif args.combined_faults:
                candidate(browser_module,data,'combined-faults')
                report['combined_faults']=json.loads((data/'combined-fault-result.json').read_text())
            elif args.combined_standard:
                candidate(browser_module,data,'combined-standard')
                report['combined']=json.loads((data/'combined-result.json').read_text())
            elif args.remote_mcp_agent:
                candidate('validation.v03_candidate_remote_agent',data,'remote-agent')
                report['remote_agent']=json.loads((data/'remote-agent-result.json').read_text())
            elif args.code_agent:
                candidate('validation.v03_candidate_code_agent',data,'code-agent')
                report['code_agent']=json.loads((data/'code-agent-result.json').read_text())
            elif browser_mode:
                candidate(browser_module,data,'browser-composite' if args.browser_composite else 'browser-agent',*browser_extra)
                report['browser_composite' if args.browser_composite else 'browser_agent']=json.loads((data/('standard-browser-result.json' if args.browser_standard else 'security-result.json' if args.browser_security else 'composite-result.json' if args.browser_composite else 'browser-agent-result.json')).read_text())
            elif args.harness:
                candidate('validation.v03_candidate_harness',data,'harness-runtime',*(['--native-only'] if args.harness_native else ['--model-only'] if args.harness_model_only else []))
                report['harness']=json.loads((data/'harness-result.json').read_text())
            else:
                candidate('validation.v03_candidate_runtime', data, 'runtime')
                report['runtime'] = json.loads((data / 'runtime-result.json').read_text())
            if args.long_memory_agent:
                candidate('validation.v03_candidate_long_memory',data,'long-memory-recovery','--recover')
                report['recovery']=json.loads((data/'long-memory-recovery.json').read_text())
            elif args.combined_faults:
                candidate(browser_module,data,'combined-fault-recovery','--recover')
                report['recovery']=json.loads((data/'combined-fault-recovery.json').read_text())
            elif args.combined_standard:
                candidate(browser_module,data,'combined-recovery','--recover')
                report['recovery']=json.loads((data/'combined-recovery.json').read_text())
            elif args.remote_mcp_agent:
                candidate('validation.v03_candidate_remote_agent',data,'remote-recovery','--recover')
                report['recovery']=json.loads((data/'remote-agent-recovery.json').read_text())
            elif args.code_agent:
                candidate('validation.v03_candidate_code_agent',data,'code-recovery','--recover')
                report['recovery']=json.loads((data/'code-agent-recovery.json').read_text())
            elif browser_mode:
                candidate(browser_module,data,'browser-recovery','--recover',*browser_extra)
                report['recovery']=json.loads((data/('standard-browser-recovery.json' if args.browser_standard else 'security-recovery.json' if args.browser_security else 'composite-recovery.json' if args.browser_composite else 'browser-recovery.json')).read_text())
            else:
                candidate('validation.v03_candidate_runtime', data, 'recovery', '--recover')
                report['recovery'] = json.loads((data / 'recovery-result.json').read_text())
                assert report['recovery']['recovered_executions'] == (0 if args.harness else 1)
            report['passed'] = True
        except Exception as error:
            report['passed'] = False
            report['error'] = type(error).__name__
            # Keep private logs for diagnosis; do not export application data.
            if (data / 'provider.sqlite3').exists() and server is not None:
                try:
                    candidate('validation.v03_candidate_long_memory' if args.long_memory_agent else 'validation.v03_candidate_remote_agent' if args.remote_mcp_agent else 'validation.v03_candidate_code_agent' if args.code_agent else browser_module if browser_mode else 'validation.v03_candidate_runtime', data, 'failure-cleanup', '--recover', *browser_extra)
                except Exception:
                    clean = False
            report['failure_cleanup_confirmed'] = clean
        finally:
            if browser_policy_loaded and clean:
                run(['apparmor_parser','-R',str(source/'deploy/v03/browser.apparmor')],capture_output=True)
                report['candidate_apparmor_unloaded']=True
            if server is not None:
                server.shutdown()
                server.server_close()
                thread.join(3)
            if paused and clean:
                run(['docker', 'unpause', worker_name], capture_output=True)
                report['production_worker_resumed'] = True
            report['services'] = {name: subprocess.run(['systemctl', 'is-active', name], capture_output=True, text=True).stdout.strip()
                                  for name in ['agentone-console-lab', 'agentone-provider-lab', 'agentone-vm-broker']}
            report['production_worker_paused_after'] = json.loads(run(['docker', 'inspect', '--format', '{{json .State}}', worker_name], capture_output=True).stdout)['Paused']
            (directory / 'PUBLIC-RESULT.json').write_text(json.dumps(report, indent=2) + '\n')
        print(json.dumps(report))


if __name__ == '__main__':
    main()
