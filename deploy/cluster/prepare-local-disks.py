"""Prepare only the two approved 600GB local disks after WWN/RAID validation."""
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess


def run(*args):
    return subprocess.check_output(args, text=True).strip()


parser = argparse.ArgumentParser()
parser.add_argument('--apply', action='store_true')
args = parser.parse_args()
node = next(n for n in json.loads(Path('/opt/agentone-bootstrap/inventory.json').read_text())['nodes']
            if n['hostname'] == socket.gethostname())
raw = run('/opt/MegaRAID/perccli/perccli64', '/c0/vall', 'show', 'all', 'J')
controller = json.loads(raw)['Controllers'][0]
assert controller['Command Status']['Status'] == 'Success'
raid = controller['Response Data']
targets = [('sdb', '/data/cubelet', 'A1CUBE'), ('sdc', '/var/lib/agentone-local', 'A1LOCAL')]
for disk, mount, label in targets:
    device = Path(node['devices_proposed_not_approved'][disk]['by_id'])
    assert str(device.resolve()) == '/dev/' + disk
    assert int(run('blockdev', '--getsize64', str(device))) == 599550590976
    props_key = next(k for k, v in raid.items() if k.endswith(' Properties') and v.get('OS Drive Name') == '/dev/' + disk)
    number = props_key.split()[0][2:]
    assert 'wwn-0x' + raid[props_key]['SCSI NAA Id'] == device.name
    assert len(raid['PDs for VD ' + number]) == 1
    assert all(p['State'] == 'Onln' for p in raid['PDs for VD ' + number])
    assert raid['/c0/v' + number][0]['TYPE'] == 'RAID0'
    assert raid['/c0/v' + number][0]['State'] == 'Optl'
    existing = subprocess.run(['blkid', '-p', '-o', 'export', str(device)], capture_output=True, text=True)
    if existing.returncode == 0:
        assert 'TYPE=xfs' in existing.stdout and 'LABEL=' + label in existing.stdout
    else:
        assert existing.returncode == 2
        assert not run('wipefs', '-n', str(device))
        assert len(run('lsblk', '-nr', '-o', 'NAME', str(device)).splitlines()) == 1
        assert not run('lsblk', '-nr', '-o', 'MOUNTPOINT', str(device))
    print('APPROVED_LOCAL_DISK', node['hostname'], device, mount, flush=True)

if not args.apply:
    print('Validation passed; no disks changed without --apply')
    raise SystemExit(0)

fstab = Path('/etc/fstab')
for disk, mount, label in targets:
    device = node['devices_proposed_not_approved'][disk]['by_id']
    if subprocess.run(['blkid', '-p', device], stdout=subprocess.DEVNULL).returncode == 2:
        subprocess.run(['mkfs.xfs', '-m', 'reflink=1', '-n', 'ftype=1', '-L', label, device], check=True)
    uuid = run('blkid', '-s', 'UUID', '-o', 'value', device)
    Path(mount).mkdir(parents=True, exist_ok=True)
    if not any(line.split()[1:2] == [mount] for line in fstab.read_text().splitlines() if line.strip() and not line.startswith('#')):
        with fstab.open('a') as stream:
            stream.write('\nUUID=' + uuid + ' ' + mount + ' xfs defaults 0 0\n')
    if not os.path.ismount(mount):
        subprocess.run(['mount', mount], check=True)
    assert run('findmnt', '-n', '-o', 'UUID', '-T', mount) == uuid

for name in ['containerd', 'kubelet']:
    source = Path('/var/lib/agentone-local') / name
    target = Path('/var/lib') / name
    source.mkdir(exist_ok=True)
    target.mkdir(exist_ok=True)
    if not os.path.ismount(target):
        assert not list(target.iterdir()), 'Refusing to hide existing runtime data: ' + str(target)
        subprocess.run(['mount', '--bind', str(source), str(target)], check=True)
    line = str(source) + ' ' + str(target) + ' none bind,x-systemd.requires-mounts-for=/var/lib/agentone-local 0 0'
    if line not in fstab.read_text():
        with fstab.open('a') as stream:
            stream.write(line + '\n')
subprocess.run(['systemctl', 'daemon-reload'], check=True)
print('LOCAL_DISKS_READY', node['hostname'], flush=True)
