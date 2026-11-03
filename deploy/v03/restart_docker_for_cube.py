"""One user-authorized Docker restart; preserve all volumes/configuration."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import urllib.request

BACKUP=Path('/opt/agent-one-lab/recovery/cube-mysql-20261027-033426')
GHOST='efe8fed344799f2950245a1608373e305c98cd10081033c750fb7737d4ca6d5c'
ALLOWED={'cube-sandbox-minio','cube-egress','cube-lifecycle-manager','cube-proxy',
         'cube-proxy-coredns','cube-sandbox-redis','agentone-provider-lab-worker-1',
         'agentone-provider-lab-api-1','agentone-console-lab-console-1'}
VOLUME='support_cube-sandbox-mysql-data'


def run(args,timeout=30):
    return subprocess.run(args,check=True,capture_output=True,text=True,timeout=timeout)


def inspect(name):
    return json.loads(run(['docker','inspect',name]).stdout)[0]


def ensure(condition,message):
    if not condition:raise RuntimeError(message)


def emit(step):
    print(json.dumps({'step':step}),flush=True)


def restore(snapshot):
    results=[]
    for saved in snapshot:
        result={'name':saved['name']}
        try:
            current=inspect(saved['name'])
            ensure(current['Image']==saved['image_id'],'Original container image changed')
            if not current['State']['Running']:
                run(['docker','start',saved['name']],timeout=60)
            result['running']=inspect(saved['name'])['State']['Running']
        except Exception as error:
            result.update(running=False,error_type=type(error).__name__)
        results.append(result)
    return results


def main():
    os.umask(0o077)
    report={'scope':'user-authorized one Docker restart and original service restoration',
            'docker_restart_attempted':False}
    previous=json.loads((BACKUP/'PUBLIC-RESULT.json').read_text())
    archive=BACKUP/'mysql-volume.tar'
    ensure(archive.is_file() and archive.stat().st_size==previous['backup_bytes'],'Original cold backup missing')
    digest=hashlib.sha256()
    with archive.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
    ensure(digest.hexdigest()==previous['backup_sha256'],'Cold backup digest mismatch')
    report['cold_backup_sha256_verified']=True
    with sqlite3.connect('file:/var/lib/agent-one-lab/provider.sqlite3?mode=ro',uri=True) as con:
        ensure(con.execute("SELECT count(*) FROM infra_executions WHERE state NOT IN ('SUCCEEDED','FAILED','CANCELED')").fetchone()[0]==0,'Active work prevents maintenance')
        ensure(con.execute("SELECT count(*) FROM runtime_leases WHERE state!='RELEASED'").fetchone()[0]==0,'Reserved leases prevent maintenance')
    snapshot=[]
    for ref in run(['docker','ps','-q']).stdout.split():
        value=inspect(ref);name=value['Name'].lstrip('/')
        ensure(name in ALLOWED,'Unapproved running container present')
        snapshot.append({'name':name,'image_id':value['Image'],
                         'restart_policy':value['HostConfig']['RestartPolicy']['Name']})
    report['before_containers']=snapshot
    folder=BACKUP/'docker-maintenance'
    folder.mkdir(mode=0o700)
    (folder/'container-snapshot.json').write_text(json.dumps(snapshot,indent=2)+'\n')
    docker_root=Path(run(['docker','info','--format','{{.DockerRootDir}}']).stdout.strip())
    for name in ['config.v2.json','hostconfig.json']:
        source=docker_root/'containers'/GHOST/name
        if source.is_file():
            target=folder/('ghost-'+name);shutil.copy2(source,target);target.chmod(0o600)
    emit('cold_backup_verified_and_private_container_metadata_saved')
    try:
        run(['systemctl','stop','cube-sandbox-mysql'],timeout=45)
        run(['docker','stop','--time','15','agentone-provider-lab-worker-1'],timeout=30)
        report['docker_restart_attempted']=True
        emit('restarting_docker_once')
        run(['systemctl','restart','docker'],timeout=120)
        report['docker_restarted']=True
        emit('docker_restarted_restoring_original_containers')
        report['restored_containers']=restore(snapshot)
        ensure(all(x['running'] for x in report['restored_containers']),'An original container failed restoration')
        run(['systemctl','start','--no-block','cube-sandbox-mysql'])
        emit('original_mysql_start_requested')
        deadline=time.monotonic()+160
        mysql=None
        while time.monotonic()<deadline:
            try:
                mysql=inspect('cube-sandbox-mysql')
                if mysql['State'].get('Health',{}).get('Status')=='healthy':break
            except Exception:pass
            time.sleep(2)
        ensure(mysql and mysql['State'].get('Health',{}).get('Status')=='healthy','MySQL did not recover; no internal metadata edits attempted')
        ensure(any(x.get('Name')==VOLUME and x.get('Destination')=='/var/lib/mysql' for x in mysql.get('Mounts',[])),'MySQL data volume changed')
        report['mysql_healthy']=True;report['original_data_volume_verified']=True
        run(['systemctl','start','--no-block','cube-sandbox-cubemaster','cube-sandbox-cube-templatecenter','cube-sandbox-cube-api','cube-sandbox-cubeops'])
        emit('mysql_healthy_waiting_for_original_cube_template')
        opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        template=None;deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            try:
                with opener.open('http://127.0.0.1:3000/templates/tpl-89d2341fdf174a0bb6897b13',timeout=3) as response:template=json.load(response)
                if template.get('status')=='READY':break
            except Exception:pass
            time.sleep(2)
        ensure(template and template.get('status')=='READY','Original Cube template is not READY')
        ensure(template.get('createRequest',{}).get('annotations',{}).get('cube.master.template.spec_fingerprint')=='98f409dec64d4e7e43c4ff3fe79876360d9e0fa009e26c9c994d900a55264039','Original template fingerprint changed')
        report['template']={'status':'READY','fingerprint_matches':True,
                            'replicas_ready':bool(template.get('replicas')) and all(x.get('status')=='READY' for x in template.get('replicas',[]))}
        report['passed']=report['template']['replicas_ready']
    except Exception as error:
        report.update(passed=False,error_type=type(error).__name__)
    finally:
        report['final_restoration']=restore(snapshot)
        subprocess.run(['systemctl','start','--no-block','cube-sandbox-mysql'],capture_output=True)
        report['services']={name:subprocess.run(['systemctl','is-active',name],capture_output=True,text=True).stdout.strip() for name in ['docker','agentone-provider-lab','agentone-console-lab','agentone-vm-broker','cube-sandbox-mysql','cube-sandbox-cubemaster','cube-sandbox-cube-templatecenter','cube-sandbox-cube-api','cube-sandbox-cubeops']}
        (folder/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report),flush=True)
    raise SystemExit(not report.get('passed'))


if __name__=='__main__':main()
