"""Fetch public immutable preview.1 guest files, verify against the recorded manifest."""
import base64,hashlib,json,subprocess
from pathlib import Path
root=Path(__file__).resolve().parents[1]
names=('conversation_runner.py','conversation_protocol.py','model_protocol_v2.py','capability_client_v2.py')
m=json.loads((root/'evidence/v03/v03-preview1-package.json').read_text())
hashes={n:m['source_sha256']['provider/'+n] for n in names}
script="""import base64,json
from pathlib import Path
p=Path('/opt/agent-one-lab/releases/stage-sources/482e6fd96ddb/provider')
print(json.dumps({n:base64.b64encode((p/n).read_bytes()).decode() for n in %r}))
"""%(names,)
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=30)
assert r.returncode==0,'Cannot read immutable public runtime sources'
raws={n:base64.b64decode(v,validate=True) for n,v in json.loads(r.stdout).items()}
assert set(raws)==set(names)
assert {n:hashlib.sha256(v).hexdigest() for n,v in raws.items()}==hashes
bid=hashlib.sha256(json.dumps(hashes,sort_keys=True,separators=(',',':')).encode()).hexdigest()
folder=root/'runtime-compat'/bid;folder.mkdir(parents=True,exist_ok=True)
for n,v in raws.items():(folder/n).write_bytes(v)
print(json.dumps({'bundle_id':bid,'verified_files':len(raws)}))
