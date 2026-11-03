"""Fixed offline Browser candidate programs; no caller supplied script or URL."""

SERVICE = r'''
import http.server,json,subprocess,threading,time,urllib.request
from pathlib import Path
HTML=b'<html><title>Agent One Browser validation</title><body><div id="result">pending</div><script>document.getElementById("result").textContent="BROWSER_JS_TOTAL="+(20+22)</script></body></html>'
class Handler(http.server.BaseHTTPRequestHandler):
 def do_GET(self):
  if self.path!='/catalog':self.send_error(404);return
  self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(HTML)
 def log_message(self,*args):pass
server=http.server.ThreadingHTTPServer(('127.0.0.1',18080),Handler)
threading.Thread(target=server.serve_forever,daemon=True).start()
driver=subprocess.Popen(['/usr/bin/chromedriver','--port=9515','--allowed-ips=127.0.0.1'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
try:
 for _ in range(100):
  try:urllib.request.urlopen('http://127.0.0.1:9515/status',timeout=1);break
  except Exception:time.sleep(.1)
 options={'binary':'/usr/lib/chromium/chromium','args':['--headless=new','--disable-gpu','--no-first-run','--disable-background-networking','--user-data-dir=/tmp/browser-profile']}
 data={'capabilities':{'alwaysMatch':{'browserName':'chrome','goog:chromeOptions':options,'timeouts':{'pageLoad':5000,'script':3000,'implicit':0}}}}
 request=urllib.request.Request('http://127.0.0.1:9515/session',json.dumps(data).encode(),{'Content-Type':'application/json'})
 with urllib.request.urlopen(request,timeout=15) as response:value=json.load(response)['value']
 Path('/tmp/agentone-browser-session.json').write_text(json.dumps({'session_id':value['sessionId'],'version':value['capabilities']['browserVersion']}))
 deadline=time.monotonic()+600
 while time.monotonic()<deadline and not Path('/tmp/agentone-browser-stop').exists():time.sleep(.1)
finally:
 driver.terminate();driver.wait(timeout=3);server.shutdown()
'''

COMMAND = r'''
import json,sys,urllib.request
from pathlib import Path
op=sys.argv[1]
if op not in ('ready','inspect','navigate_fixture','extract_fixture','shutdown'):raise ValueError('Unknown Browser candidate operation')
path=Path('/tmp/agentone-browser-session.json')
if not path.exists():print(json.dumps({'ready':False}));raise SystemExit(0)
session=json.loads(path.read_text())
if op=='ready':print(json.dumps({'ready':True}));raise SystemExit(0)
base='http://127.0.0.1:9515/session/'+session['session_id']
def post(endpoint,data):
 request=urllib.request.Request(base+endpoint,json.dumps(data).encode(),{'Content-Type':'application/json'})
 with urllib.request.urlopen(request,timeout=8) as response:
  raw=response.read(16001)
  if len(raw)>16000:raise ValueError('Browser response limit exceeded')
  return json.loads(raw)['value']
if op=='shutdown':
 try:
  with urllib.request.urlopen(urllib.request.Request(base,method='DELETE'),timeout=5) as response:response.read(1024)
 finally:Path('/tmp/agentone-browser-stop').touch()
 value={'closed':True}
elif op=='inspect':
 post('/url',{'url':'chrome://version'})
 version=post('/execute/sync',{'script':'return document.body.innerText.slice(0,6000)','args':[]})
 post('/url',{'url':'chrome://sandbox'})
 sandbox=post('/execute/sync',{'script':'return document.body.innerText.slice(0,6000)','args':[]})
 value={'version':session['version'],'version_page':version,'sandbox_page':sandbox}
elif op=='navigate_fixture':
 post('/url',{'url':'http://127.0.0.1:18080/catalog'})
 value={'navigated':True}
else:
 value=post('/execute/sync',{'script':'return {title:document.title,text:document.body.innerText.slice(0,8192),url:location.href}','args':[]})
print(json.dumps(value))
'''
