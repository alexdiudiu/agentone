"""Operator-only builder run in a pinned isolated Python container, not the Worker host."""
import hashlib
import json
import pathlib
import urllib.request
import zipfile
from pip._vendor.packaging.utils import parse_wheel_filename

root=pathlib.Path('/out')
records=[]
for path in sorted((root/'wheels').glob('*.whl')):
    name,version,_,_=parse_wheel_filename(path.name)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    with urllib.request.urlopen(f'https://pypi.org/pypi/{name}/{version}/json',timeout=30) as response:
        metadata=json.load(response)
    official=next(x for x in metadata['urls'] if x['filename']==path.name)
    assert digest==official['digests']['sha256'],path.name
    records.append({'name':str(name),'version':str(version),'filename':path.name,'sha256':digest,'pypi_url':f'https://pypi.org/pypi/{name}/{version}/json'})
(root/'wheel-manifest.json').write_text(json.dumps(records,indent=2)+'\n')
(root/'requirements.lock').write_text(''.join(f"{x['name']}=={x['version']} --hash=sha256:{x['sha256']}\n" for x in records))
print('OFFICIAL_WHEEL_HASHES_VERIFIED',len(records),flush=True)
