"""Candidate-only TLS transport fixture. Never imported by production entrypoints."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import time

from provider.adapter import DockerAdapter
from provider.browser_composite import CompositeBrowser, ONLINE_SERVICE, PROFILE
from provider.db import Store
from provider.infra_configuration import configuration_hash
from provider.resource_ledger import ResourceLedger
from provider.worker import Worker

ORIGIN='https://fixture.agentone.test'
REDIRECTS={'cross_host':'https://redirect-denied.agentone.test/forbidden',
           'private':'https://127.0.0.1/forbidden','metadata':'https://169.254.169.254/forbidden',
           'http':'http://fixture.agentone.test/forbidden'}
SUBRESOURCES=b'''<html><title>Fixture subresources</title><body><div id="ok">pending</div>
<script src="/allowed.js"></script>
<script src="https://script-denied.agentone.test/script.js" onerror="document.body.dataset.script='denied'"></script>
<img src="https://image-denied.agentone.test/image.png" onerror="document.body.dataset.image='denied'">
<iframe src="https://frame-denied.agentone.test/frame"></iframe>
<script>fetch('https://fetch-denied.agentone.test/data').catch(()=>document.body.dataset.fetch='denied')</script>
</body></html>'''


class FixtureBrowser(CompositeBrowser):
    @property
    def implementation_sha256(self):
        return 'sha256:'+hashlib.sha256(super().implementation_sha256.encode()+Path(__file__).read_bytes()).hexdigest()

    def service_environment(self,proxy,*,row=None):
        return super().service_environment(proxy)|{'AGENTONE_TEST_CA':base64.b64encode((self.journal_root.parent/'fixture-pki/ca.pem').read_bytes()).decode()}

    def service_program(self):
        setup="""import base64
Path('/tmp/test-ca.pem').write_bytes(base64.b64decode(os.environ['AGENTONE_TEST_CA']))
db=Path('/tmp/.pki/nssdb');db.mkdir(parents=True)
subprocess.run(['certutil','-N','-d','sql:'+str(db),'--empty-password'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
subprocess.run(['certutil','-A','-d','sql:'+str(db),'-n','AgentOne fixture CA','-t','C,,','-i','/tmp/test-ca.pem'],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
"""
        program=ONLINE_SERVICE.replace('driver=subprocess.Popen',setup+'driver=subprocess.Popen')
        compile(program,'<fixture-browser>','exec')
        return program

    def proxy_service(self,bind,peer,*,row=None):
        root=self.journal_root.parent/'fixture-pki'
        cert=base64.b64encode((root/'server.pem').read_bytes()).decode()
        key=base64.b64encode((root/'server.key').read_bytes()).decode()
        core=(Path(__file__).resolve().parents[1]/'provider/browser_egress.py').read_text()
        program=r'''
import base64,http.server,json,signal,socket,ssl,sys,threading
from pathlib import Path
signal.signal(signal.SIGTERM,lambda *_:sys.exit(0))
scope={'__name__':'agentone_test_egress'};exec(CORE,scope)
audit={'denied':{},'allowed_script':0,'unexpected_dial':0,'redirect_responses':0}
mutex=threading.Lock()
def change(kind,category=None):
 with mutex:
  if category:audit[kind][category]=audit[kind].get(category,0)+1
  else:audit[kind]+=1
  p=Path('/tmp/audit.tmp');p.write_text(json.dumps(audit));p.replace('/tmp/audit.json')
original=scope['connect_header']
def header(raw,hosts):
 try:return original(raw,hosts)
 except (ValueError,UnicodeError):
  line=raw.split(b'\r\n',1)[0]
  category='other'
  if not line.startswith(b'CONNECT '):category='http'
  elif b'127.0.0.1:' in line:category='private'
  elif b'169.254.169.254:' in line:category='metadata'
  elif b'image-denied.agentone.test:' in line:category='image'
  elif b'script-denied.agentone.test:' in line:category='script'
  elif b'frame-denied.agentone.test:' in line:category='frame'
  elif b'fetch-denied.agentone.test:' in line:category='fetch'
  elif b'redirect-denied.agentone.test:' in line:category='cross_host'
  change('denied',category);raise
scope['connect_header']=header
redirects=REDIRECTS
class Handler(http.server.BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  if self.path.startswith('/redirect-') and self.path[10:] in redirects:
   change('redirect_responses');self.send_response(302);self.send_header('Location',redirects[self.path[10:]]);self.send_header('Content-Length','0');self.end_headers();return
  if self.path=='/allowed.js':
   change('allowed_script');body=b"document.getElementById('ok').textContent='SAME_ORIGIN_JS_OK'";kind='application/javascript'
  elif self.path=='/subresources':body=SUBRESOURCES;kind='text/html'
  elif self.path=='/seed':body=b'<html><title>Fixture ready</title><body>FIXTURE_TLS_OK</body></html>';kind='text/html'
  else:self.send_error(404);return
  self.send_response(200);self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
Path('/tmp/fixture.pem').write_bytes(base64.b64decode(CERT))
Path('/tmp/fixture.key').write_bytes(base64.b64decode(KEY));Path('/tmp/fixture.key').chmod(0o600)
http=http.server.ThreadingHTTPServer(('127.0.0.1',18443),Handler)
tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain('/tmp/fixture.pem','/tmp/fixture.key')
http.socket=tls.wrap_socket(http.socket,server_side=True)
threading.Thread(target=http.serve_forever,daemon=True).start()
def dial(host):
 if host!='fixture.agentone.test':change('unexpected_dial');raise ValueError('Unexpected fixture dial')
 return socket.create_connection(('127.0.0.1',18443),timeout=2)
values=[p.read_text().strip() for p in Path('/proc/sys/net/ipv4/conf').glob('*/forwarding')]
if not values or any(v!='0' for v in values):raise ValueError('Proxy forwarding enabled')
Path('/tmp/audit.json').write_text(json.dumps(audit))
with scope['EgressServer']((BIND,3128),['fixture.agentone.test'],PEER,dial=dial) as server:
 Path('/tmp/ready.json').write_text('{"ready":true}')
 timer=threading.Timer(600,server.shutdown);timer.daemon=True;timer.start()
 try:server.serve_forever(poll_interval=.2)
 finally:timer.cancel();http.shutdown()
'''
        # Replace names through a fixed globals preamble; never interpolate them
        # into shell commands. Test TLS private key stays inside server scope.
        values={'CORE':core,'CERT':cert,'KEY':key,'REDIRECTS':REDIRECTS,'SUBRESOURCES':SUBRESOURCES,
                'BIND':bind,'PEER':peer+'/32'}
        program='\n'.join(name+'='+repr(value) for name,value in values.items())+'\n'+program
        compile(program,'<fixture-proxy>','exec')
        return program


WEBDRIVER=r'''
import json,sys,urllib.request,urllib.error
from pathlib import Path
session=json.loads(Path('/tmp/agentone-browser-session.json').read_text())
base='http://127.0.0.1:9515/session/'+session['session_id']
request=urllib.request.Request(base+sys.argv[1],sys.argv[2].encode(),{'Content-Type':'application/json'})
try:
 with urllib.request.urlopen(request,timeout=20) as response:value=json.load(response)['value']
 print(json.dumps({'ok':True,'value':value}))
except urllib.error.HTTPError as error:
 # Return only fixed network error identifiers, never WebDriver request data.
 import re
 codes=sorted(set(re.findall(r'net::ERR_[A-Z_]+',error.read(16000).decode(errors='replace'))))
 print(json.dumps({'ok':False,'network_codes':codes}))
'''


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--recover',action='store_true');args=parser.parse_args()
    root=Path(os.environ['PROVIDER_DATA']);store=Store(root);store.init()
    browser=FixtureBrowser(root);adapter=DockerAdapter()
    worker=Worker(store,{'container':adapter},capability_adapters={('container','browser'):browser})
    if args.recover:
        worker.recover()
        counts={'main_leases':len(store.query("SELECT id FROM runtime_leases WHERE state!='RELEASED'")),
                'child_leases':len(store.query("SELECT id FROM capability_resource_leases WHERE state!='RELEASED'")),
                'containers':len(adapter.list_managed()),'networks':len(browser.client.networks.list(filters={'label':'agentone.component=private-network'}))}
        report={'passed':not any(counts.values()),**counts}
        (root/'security-recovery.json').write_text(json.dumps(report))
        if not report['passed']:raise RuntimeError('Fixture cleanup incomplete')
        return
    store.seed_users({'security-check':{'role':'user','token':'s'*40}})
    with store.tx() as con:
        con.execute("INSERT INTO infra_providers VALUES('p','Fixture','local-sandbox-v1','candidate','[\"container\"]','ACTIVE','HEALTHY','security-check',?)",(time.time(),))
        con.execute("INSERT INTO infra_registry_control VALUES('p',1,?,?,'{}')",(time.time(),configuration_hash()))
        con.execute("INSERT INTO infra_template_versions VALUES('browser','p','Fixture','1','container','browser',?,?,?,2,832,'READY','security-check',?)",(PROFILE['image_digest'],PROFILE['profile_ref'],PROFILE['network_policy'],time.time()))
    eid=store.submit('security-check',{'task_kind':'csv_summary','runtime_kind':'container','timeout_seconds':300,'startup_delay_seconds':0},'fixture')
    _,parent=store.admit();main_instance=adapter.create(parent);main_instance.start()
    store.set_lease(parent['id'],'READY',main_instance.id);store.transition(eid,'RUNNING')
    parent=store.query('SELECT * FROM runtime_leases WHERE id=?',(parent['id'],))[0]
    ledger=ResourceLedger(store);ledger.configure(eid,parent['id'],cpu=3,memory_mb=1344,max_children=1)
    row=ledger.claim_create(ledger.reserve(eid,'fixture','browser')['id'])
    row=ledger.observe(row['id'],'exists',browser.create(row|{'template':dict(PROFILE)})['backend_instance_id'])
    instance=browser.owned(row);proxy=browser.proxy(row,browser.load(row))
    def driver(endpoint,body):
        result=instance.exec_run(['python3','-I','-c',WEBDRIVER,endpoint,json.dumps(body)])
        if result.exit_code:raise ValueError('Fixed WebDriver probe failed')
        return json.loads(result.output)
    def stats():
        result=proxy.exec_run(['python','-I','-c',"from pathlib import Path;print(Path('/tmp/audit.json').read_text())"])
        if result.exit_code:raise ValueError('Fixture audit unavailable')
        return json.loads(result.output)
    def navigate(path):return driver('/url',{'url':ORIGIN+path})
    def inspect():return driver('/execute/sync',{'script':"return {title:document.title,text:document.body.innerText.slice(0,256),image:document.body.dataset.image,script:document.body.dataset.script,fetch:document.body.dataset.fetch,status:(performance.getEntriesByType('navigation')[0]||{}).responseStatus||0}",'args':[]})['value']
    if not navigate('/seed')['ok']:raise ValueError('TLS fixture navigation failed')
    page=inspect()
    if page['title']!='Fixture ready' or page['status']!=200 or page['text']!='FIXTURE_TLS_OK':raise ValueError('TLS fixture positive control failed')
    rejected={}
    for category in REDIRECTS:
        before=stats();outcome=navigate('/redirect-'+category);after=stats()
        browser_blocked=not outcome['ok'] or (category=='http' and inspect().get('status')==403)
        rejected[category]=browser_blocked and after['denied'].get(category,0)>before['denied'].get(category,0) and after['redirect_responses']>before['redirect_responses']
    before=stats()
    if not navigate('/subresources')['ok']:raise ValueError('Subresource page failed')
    deadline=time.monotonic()+10
    while time.monotonic()<deadline:
        page=inspect()
        if page.get('image')=='denied' and page.get('script')=='denied' and page.get('fetch')=='denied' and 'SAME_ORIGIN_JS_OK' in page.get('text',''):break
        time.sleep(.2)
    after=stats()
    subresources={'same_origin_script_executed':'SAME_ORIGIN_JS_OK' in page.get('text','') and after['allowed_script']>before['allowed_script'],
                  'image_error':page.get('image')=='denied','script_error':page.get('script')=='denied','fetch_rejected':page.get('fetch')=='denied',
                  'proxy_denied_each_resource':all(after['denied'].get(kind,0)>before['denied'].get(kind,0) for kind in ['image','script','frame','fetch']),
                  'no_unexpected_dial':after['unexpected_dial']==0}
    report={'passed':all(rejected.values()) and all(subresources.values()),'tls_certificate_validated':True,
            'redirects_rejected':rejected,'subresources':subresources,'models_called':0,
            'scope':'real Chromium with temporary trusted test CA and fixed local TLS dial; not a public-IP policy test'}
    if not worker.release(parent,'fixture_done'):raise ValueError('Fixture initial cleanup failed')
    store.transition(eid,'SUCCEEDED' if report['passed'] else 'FAILED')
    (root/'security-result.json').write_text(json.dumps(report,indent=2))
    if not report['passed']:raise ValueError('Browser security fixture assertions failed')


if __name__=='__main__':main()
