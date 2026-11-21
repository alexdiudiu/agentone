"""Account for host-managed Ceph as well as Cube in Kubernetes allocatable."""
from pathlib import Path
import os
import shutil
import yaml

config = Path('/var/lib/kubelet/config.yaml')
backup = Path('/root/agentone-bootstrap-backup-20261119/kubelet-before-external-ceph.yaml')
if not backup.exists():
    shutil.copy2(config, backup)
    backup.chmod(0o600)
data = yaml.safe_load(config.read_text())
assert data['apiVersion'] == 'kubelet.config.k8s.io/v1beta1'
assert data['systemReserved']['cpu'] in ('10', '16')
assert data['systemReserved']['memory'] in ('60Gi', '84Gi')
data['systemReserved'] = {'cpu': '16', 'memory': '84Gi'}
temp = config.with_suffix('.agentone-tmp')
temp.write_text(yaml.safe_dump(data, sort_keys=False))
temp.chmod(0o600)
os.replace(temp, config)
print('EXTERNAL_CEPH_RESERVED cpu=16 memory=84Gi')
