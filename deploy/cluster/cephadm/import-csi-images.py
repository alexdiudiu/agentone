"""Distribute checksum-pinned public images over the storage network."""
import concurrent.futures,json,subprocess,shlex
from pathlib import Path
items=json.loads(Path(__file__).with_name('csi-images.json').read_text())
def install(suffix):
 commands=['set -eu', 'mkdir -p /opt/agentone-bootstrap/public-artifacts']
 for item in items:
  name=item['file']; path='/opt/agentone-bootstrap/public-artifacts/'+name
  if suffix!='15':commands.append('curl --fail --silent --show-error http://10.34.3.15:18081/'+name+' -o '+path)
  commands.append('echo '+shlex.quote(item['sha256']+'  '+path)+' | sha256sum -c -')
  commands.append('ctr -n k8s.io images import '+path+' >/dev/null')
 subprocess.run(['ssh','-S','/tmp/agentone-ssh-'+suffix,'root@172.16.3.'+suffix,'\n'.join(commands)],check=True)
 print('CSI_IMAGES_IMPORTED',suffix,flush=True)
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:list(pool.map(install,['11','12','14','15']))
