"""Create the Cube S3 block-volume secret without printing credentials."""
import base64
import json
import subprocess

raw = subprocess.check_output(['kubectl', '-n', 'cube-system', 'get', 'secret', 'cube-ceph-s3', '-o', 'json'])
source = json.loads(raw)['data']
access = base64.b64decode(source['s3-access-key-id']).decode()
secret = base64.b64decode(source['s3-secret-access-key']).decode()
assert all('\n' not in x and '"' not in x for x in (access, secret))
config = '\n'.join([f'access_key_id="{access}"', f'secret_access_key="{secret}"',
                    'endpoint="ceph-rgw.ceph-csi.svc.cluster.local"', 'region="us-east-1"',
                    'buckets=["cube-s3lvol"]', 'path_style="true"', 'no_tls="true"', ''])
obj = {'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': 'cube-s3lvol-ceph',
       'namespace': 'cube-system'}, 'type': 'Opaque', 'stringData': {'s3.cfg': config}}
subprocess.run(['kubectl', 'apply', '-f', '-'], input=json.dumps(obj), text=True, check=True)
