"""Freeze only fixed MCP sources; no models, secrets, browser or production mutation."""
import base64,hashlib,io,json,subprocess,zipfile
from pathlib import Path
root=Path(__file__).resolve().parents[1]
files=['provider/business_backend.py','provider/business_contract.py','provider/business_bridge.py','provider/business_server.py']
archive=io.BytesIO()
with zipfile.ZipFile(archive,'w') as z:
    for name in files:z.writestr(name,(root/name).read_bytes())
raw=archive.getvalue()
script='ARCHIVE='+repr(base64.b64encode(raw).decode())+'\n'+'''
import base64,io,json,os,subprocess,tempfile,zipfile
from pathlib import Path
os.umask(0o077)
directory=Path(tempfile.mkdtemp(prefix='agentone-v04-business-sdk-'))
with zipfile.ZipFile(io.BytesIO(base64.b64decode(ARCHIVE))) as z:z.extractall(directory)
for path in [directory,*directory.rglob('*')]:
 os.chown(path,0,10001);path.chmod(0o750 if path.is_dir() else 0o640)
(directory/'provider/__init__.py').write_text('')
os.chown(directory/'provider/__init__.py',0,10001);(directory/'provider/__init__.py').chmod(0o640)
image=subprocess.check_output(['docker','inspect','--format','{{.Image}}','agentone-provider-lab-api-1'],text=True).strip()
code="""import json
from provider.business_backend import BusinessBackend
b=BusinessBackend({'policy_id':'PUBLIC-TEST-POLICY','version':'1','limits_cents':{'hotel':50000,'meal':10000,'taxi':20000}})
listing=b({'seq':1,'op':'mcp.list'})
result=b({'seq':2,'op':'mcp.call','tool':'expense_check','arguments':{'category':'hotel','amount_cents':60000}})
assert result['result']['status']=='OVER_LIMIT' and result['result']['limit_cents']==50000
assert listing['sdk_version']=='2.3.0' and listing['transport']=='stdio'
print(json.dumps({'passed':True,'sdk_version':listing['sdk_version'],'transport':listing['transport'],'server_name':listing['server_name'],'tool':'expense_check','policy_id':result['result']['policy_id'],'status':result['result']['status'],'synthetic_policy':True}))
"""
command=['docker','run','--rm','--network','none','--read-only','--user','10001:10001','--cap-drop','ALL','--security-opt','no-new-privileges','--pids-limit','64','--memory','192m','--cpus','1','--tmpfs','/tmp:size=16m','--workdir','/candidate','-e','PYTHONPATH=/candidate','--mount','type=bind,src='+str(directory)+',dst=/candidate,readonly',image,'python','-B','-c',code]
result=subprocess.run(command,capture_output=True,text=True,timeout=30)
(directory/'private-stderr.log').write_text(result.stderr)
if result.returncode:
 print(json.dumps({'passed':False,'error':'SDK candidate failed','private_server_directory':str(directory)}));raise SystemExit(1)
report=json.loads(result.stdout);report.update(dependency_image=image,scope='isolated official SDK only; no model/browser/runtime task or production cutover')
print(json.dumps(report))
'''
r=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=60)
if not r.stdout.strip():raise SystemExit('SDK candidate transport failed; no private diagnostics exported')
report=json.loads(r.stdout);report['archive_sha256']=hashlib.sha256(raw).hexdigest();report['source_sha256']={name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in files}
(root/'evidence/v04/v44c-sdk-real.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps({k:v for k,v in report.items() if k!='source_sha256'},indent=2));raise SystemExit(not report['passed'])
