"""Read-only check immediately before first Ceph OSD creation."""
import json
from pathlib import Path
import socket
import subprocess

node = next(n for n in json.loads(Path('/opt/agentone-bootstrap/inventory.json').read_text())['nodes']
            if n['hostname'] == socket.gethostname())
controller = json.loads(subprocess.check_output(
    ['/opt/MegaRAID/perccli/perccli64', '/c0/vall', 'show', 'all', 'J'], text=True))['Controllers'][0]
assert controller['Command Status']['Status'] == 'Success'
raid = controller['Response Data']
for disk, spec in node['devices_proposed_not_approved'].items():
    if spec['purpose'] != 'ceph-osd':
        continue
    device = spec['by_id']
    assert str(Path(device).resolve()) == '/dev/' + disk
    props = next(k for k, v in raid.items() if k.endswith(' Properties') and v.get('OS Drive Name') == '/dev/' + disk)
    number = props.split()[0][2:]
    assert 'wwn-0x' + raid[props]['SCSI NAA Id'] == Path(device).name
    assert len(raid['PDs for VD ' + number]) == 1
    assert raid['PDs for VD ' + number][0]['State'] == 'Onln'
    assert raid['/c0/v' + number][0]['TYPE'] == 'RAID0'
    assert raid['/c0/v' + number][0]['State'] == 'Optl'
    assert int(subprocess.check_output(['blockdev', '--getsize64', device], text=True)) == 4000225165312
    assert subprocess.run(['blkid', '-p', device], stdout=subprocess.DEVNULL).returncode == 2
    assert not subprocess.check_output(['wipefs', '-n', device], text=True).strip()
    assert not subprocess.check_output(['lsblk', '-nr', '-o', 'MOUNTPOINT', device], text=True).strip()
    assert len(subprocess.check_output(['lsblk', '-nr', '-o', 'NAME', device], text=True).splitlines()) == 1
    print('EMPTY_APPROVED_OSD', node['hostname'], disk, device)
