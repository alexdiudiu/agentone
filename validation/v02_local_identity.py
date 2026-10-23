"""Isolated local identity/resource rehearsal. Starts no Worker, model, VM or container."""
import argparse,base64,json,os,secrets,signal,subprocess,sys,tempfile,time
from pathlib import Path
from urllib.request import urlopen
from provider.db import Store
from provider.products import Products
from console.accounts import Accounts
from console.v2_client import OwnerClient
from console.v2_app import create_app
import uvicorn

def main():
    p=argparse.ArgumentParser();p.add_argument('--root');p.add_argument('--port',type=int,default=18281);p.add_argument('--provider-port',type=int,default=18282);args=p.parse_args()
    root=Path(args.root) if args.root else Path(tempfile.mkdtemp(prefix='agentone-v02-identity-'));root.mkdir(mode=0o700,parents=True,exist_ok=True);root.chmod(0o700);os.umask(0o077)
    if (root/'fixture.json').exists():raise SystemExit('Existing rehearsal is not reset or reseeded; use a fresh directory.')
    users={owner:{'role':'user','token':secrets.token_urlsafe(32),'grants':['register','publish','invoke','workspace_write']} for owner in ('v2-local-a','v2-local-b','lab-builder')}
    credentials=root/'users.json';credentials.write_text(json.dumps(users));credentials.chmod(0o600)
    accounts=Accounts(root/'identity');accounts_data={};store=Store(root/'provider');store.init();store.seed_users(users);products=Products(store)
    source=(Path(__file__).resolve().parents[1]/'console/templates/stdlib-v1.py').read_bytes()
    import hashlib
    fixture={'root':str(root),'console_port':args.port,'provider_port':args.provider_port,'worker_started':False,'real_model_calls':0,'accounts':{},'resources':{}}
    for username,owner,role in [('developer-a','v2-local-a','developer'),('developer-b','v2-local-b','admin')]:
        password=secrets.token_urlsafe(20);account=accounts.create(username,password,owner,role);fixture['accounts'][username]={'password':password,'id':account.id,'owner':owner}
        product=products.register(owner,{'name':('A' if username.endswith('a') else 'B')+' 的私有 Agent','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1'},'local-fixture-register')
        pub=products.publish(owner,product['id'],{'runtime_kind':'vm','timeout_seconds':180,'memory_operations':['get','put'],'mcp_tools':[],'model':False},'local-fixture-publish')
        products.upload_csv(owner,pub['id'],{'expected_workspace_revision':0,'csv_text':'amount,quantity\n'+('101,1' if username.endswith('a') else '202,2')+'\n'},'local-fixture-csv')
        eid=products.submit(owner,pub['id'],{'expected_workspace_revision':1,'input':{'message':'Isolated fixture; no Worker'}},'local-fixture-invoke')
        store.artifact(eid,'report.md',('身份隔离验收夹具，非Agent生成：'+username+'\n').encode())
        fixture['resources'][username]={'product_id':product['id'],'publication_id':pub['id'],'workspace_id':pub['workspace_id'],'session_id':pub['session_id'],'memory_id':pub['memory_id'],'execution_id':eid,'artifact_id':store.query('SELECT id FROM artifacts WHERE execution_id=?',(eid,))[0]['id']}
    legacy=products.register('lab-builder',{'name':'旧共享身份保留资产','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1'},'legacy-fixture')
    fixture['legacy_product_id']=legacy['id'];(root/'fixture.json').write_text(json.dumps(fixture,ensure_ascii=False));(root/'fixture.json').chmod(0o600)
    env=os.environ|{'PROVIDER_DATA':str(root/'provider'),'PROVIDER_USERS':str(credentials),'PROVIDER_REVISION':'v01-baseline-local-identity-test'}
    child=subprocess.Popen([sys.executable,'-m','uvicorn','provider.api:app','--host','127.0.0.1','--port',str(args.provider_port),'--log-level','warning','--no-access-log'],env=env)
    try:
        for _ in range(100):
            if child.poll() is not None:raise RuntimeError('Isolated Provider exited')
            try:
                with urlopen('http://127.0.0.1:'+str(args.provider_port)+'/health',timeout=.2) as r:assert json.load(r)['status']=='ok'
                break
            except OSError:time.sleep(.05)
        else:raise RuntimeError('Isolated Provider did not become ready')
        print(json.dumps({'console':'http://127.0.0.1:'+str(args.port)+'/console/v2/','fixture_private':str(root/'fixture.json'),'worker_started':False,'real_model_calls':0}),flush=True)
        app=create_app(accounts,('http://127.0.0.1:'+str(args.port),),secure_cookie=False,client=OwnerClient(credentials,provider_origin='http://127.0.0.1:'+str(args.provider_port)))
        uvicorn.run(app,host='127.0.0.1',port=args.port,log_level='warning',access_log=False)
    finally:
        child.terminate()
        try:child.wait(timeout=5)
        except subprocess.TimeoutExpired:child.kill();child.wait()
if __name__=='__main__':main()
