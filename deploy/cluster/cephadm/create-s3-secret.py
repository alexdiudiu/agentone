"""Create a Cube-only RGW identity; keep generated keys out of logs."""
import json,subprocess,os
from pathlib import Path
raw=subprocess.check_output(['cephadm','shell','--','radosgw-admin','user','create','--rgw-realm=agentone','--rgw-zone=agentone','--uid=cube-runtime','--display-name=CubeSandbox runtime'],text=True)
user=json.loads(raw)
p=Path('/root/agentone-ceph-private/cube-rgw-user.json');p.write_text(raw);p.chmod(0o600)
key=user['keys'][0]
# Namespace-local copies for validation; the Cube deployment will receive its own copy.
obj=dict(apiVersion='v1',kind='Secret',metadata=dict(name='cube-ceph-s3',namespace='ceph-csi'),type='Opaque',stringData={'s3-access-key-id':key['access_key'],'s3-secret-access-key':key['secret_key']})
subprocess.run(['kubectl','apply','-f','-'],input=json.dumps(obj),text=True,check=True,stdout=subprocess.DEVNULL)
print('CUBE_RGW_IDENTITY_READY')
