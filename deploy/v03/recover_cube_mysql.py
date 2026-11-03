"""Server-only scoped recovery of an uninspectable stopped MySQL record.

Never deletes volumes or edits DB files/configuration. Backups stay root-only.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

VOLUME='support_cube-sandbox-mysql-data'
LABELS=['label=com.docker.compose.project=support','label=com.docker.compose.service=mysql']
UNIT='cube-sandbox-mysql'


def run(args,**kwargs):
    return subprocess.run(args,check=True,text=True,capture_output=True,**kwargs)


def ensure(condition,message):
    if not condition:raise RuntimeError(message)


def ghosts():
    result=run(['docker','ps','-aq','--no-trunc']+sum((['--filter',x] for x in LABELS),[])).stdout.split()
    ensure(len(result)==1,'Expected exactly one MySQL project record')
    ref=result[0]
    inspected=subprocess.run(['docker','inspect',ref],capture_output=True,text=True)
    ensure(inspected.returncode!=0 and any(text in inspected.stderr.lower() for text in ('no such object','no such container')),'Record is inspectable or inspection failed for another reason; recovery does not apply')
    return ref


def main():
    os.umask(0o077)
    report={'scope':'scoped Cube MySQL ghost-record recovery; no volume removal or DB/config edits'}
    ref=ghosts()
    volume=json.loads(run(['docker','volume','inspect',VOLUME]).stdout)[0]
    data=Path(volume['Mountpoint'])
    ensure((data/'mysql').is_dir() and (data/'auto.cnf').is_file() and (data/'ibdata1').is_file(),'Original MySQL data markers missing')
    ensure(not run(['docker','ps','-q','--filter','volume='+VOLUME]).stdout.strip(),'Volume is in use')
    size=int(run(['du','-sb',str(data)]).stdout.split()[0])
    base=Path('/opt/agent-one-lab/recovery')
    base.mkdir(mode=0o700,exist_ok=True)
    ensure(shutil.disk_usage(base).free>size+512*1024**2,'Insufficient backup space')
    folder=base/('cube-mysql-'+time.strftime('%Y%m%d-%H%M%S'))
    folder.mkdir(mode=0o700)
    report['server_private_backup_directory']=str(folder)
    stopped=False
    try:
        run(['systemctl','stop',UNIT],timeout=45);stopped=True
        ensure(ghosts()==ref,'MySQL record changed')
        ensure(not run(['docker','ps','-q','--filter','volume='+VOLUME]).stdout.strip(),'Volume became active')
        archive=folder/'mysql-volume.tar'
        run(['tar','--one-file-system','--numeric-owner','-cpf',str(archive),'-C',str(data),'.'],timeout=240)
        archive.chmod(0o600)
        digest=hashlib.sha256()
        with archive.open('rb') as stream:
            for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
        report.update(backup_bytes=archive.stat().st_size,backup_sha256=digest.hexdigest(),volume=VOLUME)
        print(json.dumps({'step':'private_cold_backup_complete','bytes':archive.stat().st_size}),flush=True)
        result=run(['docker','container','rm','--force',ref],timeout=45)
        report['ghost_remove_returncode']=result.returncode
        remaining=run(['docker','ps','-aq','--no-trunc']+sum((['--filter',x] for x in LABELS),[])).stdout.split()
        ensure(ref not in remaining,'Ghost record still present')
        run(['systemctl','start','--no-block',UNIT]);stopped=False
        print(json.dumps({'step':'original_mysql_service_start_requested'}),flush=True)
        deadline=time.monotonic()+150
        healthy=False
        while time.monotonic()<deadline:
            value=subprocess.run(['docker','inspect','--format','{{json .State}}','cube-sandbox-mysql'],capture_output=True,text=True)
            if value.returncode==0:
                state=json.loads(value.stdout)
                if state.get('Health',{}).get('Status')=='healthy':
                    healthy=True;break
            time.sleep(2)
        report['mysql_healthy']=healthy
        if healthy:
            run(['systemctl','start','--no-block','cube-sandbox-cubemaster','cube-sandbox-cube-templatecenter','cube-sandbox-cube-api','cube-sandbox-cubeops'],timeout=20)
        report['passed']=healthy
    except Exception as error:
        report.update(passed=False,error_type=type(error).__name__)
    finally:
        if stopped:subprocess.run(['systemctl','start','--no-block',UNIT],capture_output=True)
        (folder/'PUBLIC-RESULT.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report),flush=True)
    raise SystemExit(not report['passed'])


if __name__=='__main__':main()
