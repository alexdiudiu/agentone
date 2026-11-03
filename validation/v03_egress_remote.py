"""Real public TLS tunnel proof for policy core; no Browser attached."""
import base64
import hashlib
import json
from pathlib import Path
import subprocess

root=Path(__file__).resolve().parents[1]
source=(root/'provider/browser_egress.py').read_bytes()
script=r'''
import base64,json,socket,ssl,threading,types,urllib.request
module=types.ModuleType('candidate_egress')
exec(compile(base64.b64decode(SOURCE),'<candidate-egress>','exec'),module.__dict__)
report={'scope':'real fixed public HTTPS CONNECT policy core; no Browser/Agent/model/production data or configuration change'}
addresses=[]
def dial(host):
 def resolver(name):
  values=module.resolve_public(name);addresses.extend(values);return values
 try:return module.connect_pinned(host,resolver)
 except Exception as error:
  report['dial_error_type']=type(error).__name__
  raise
def health():
 with urllib.request.urlopen('http://127.0.0.1:18100/health',timeout=5) as response:return json.load(response)
def headers(conn):
 result=b''
 while not result.endswith(b'\r\n\r\n'):
  chunk=conn.recv(1)
  if not chunk:break
  result+=chunk
  assert len(result)<=8192
 return result
report['before_health']=health()
with module.EgressServer(('127.0.0.1',0),['example.com'],'127.0.0.0/8',dial=dial) as proxy:
 thread=threading.Thread(target=proxy.serve_forever,daemon=True);thread.start()
 try:
  with socket.create_connection(proxy.server_address,timeout=12) as raw:
   raw.sendall(b'CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n')
   status=headers(raw)
   assert b'200' in status,json.dumps({'proxy_status':status.split(b'\r\n')[0].decode('ascii'),'dial_error_type':report.get('dial_error_type'),'addresses':addresses})
   with ssl.create_default_context().wrap_socket(raw,server_hostname='example.com') as secure:
    secure.settimeout(10)
    secure.sendall(b'HEAD / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\n\r\n')
    line=secure.recv(1024).split(b'\r\n')[0].decode('ascii')
    assert ' 200 ' in line
    report['tls']={'verified':True,'version':secure.version(),'status_line':line,'public_addresses_checked':sorted(set(addresses))}
  denials=[]
  for request in [b'CONNECT 169.254.169.254:443 HTTP/1.1\r\n\r\n',b'CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n',b'CONNECT example.org:443 HTTP/1.1\r\n\r\n',b'CONNECT example.com:80 HTTP/1.1\r\n\r\n',b'GET http://example.com/ HTTP/1.1\r\n\r\n']:
   with socket.create_connection(proxy.server_address,timeout=5) as conn:
    conn.sendall(request);denials.append(b'403' in headers(conn))
  report['denied_cases']={'metadata':denials[0],'loopback':denials[1],'unlisted_host':denials[2],'non_443':denials[3],'plain_http':denials[4]}
  report['passed']=all(denials)
  report['encrypted_bytes_and_headers']=proxy.byte_count
 finally:proxy.shutdown();thread.join(3)
report['listener_closed']=True
report['after_health']=health()
report['passed']=report['passed'] and report['after_health']['status']=='ok' and report['before_health']['revision']==report['after_health']['revision']
print(json.dumps(report))
'''.replace('SOURCE',repr(base64.b64encode(source).decode()))
compile(script,'<egress-proof-remote>','exec')
result=subprocess.run(['ssh','-o','BatchMode=yes','-o','ConnectTimeout=8','root@192.168.12.215','python3 -'],input=script,capture_output=True,text=True,timeout=90)
if result.returncode:
    lines=result.stderr.splitlines()
    report={'passed':False,'exit_code':result.returncode,'scope':'fixed public HEAD candidate only',
            'diagnostic':lines[-1][:300] if lines else 'NO_DIAGNOSTIC',
            'code_positions':[line[:200] for line in lines if line.lstrip().startswith('File ')]}
    (root/'evidence/v03/v33b2b1-egress-failed.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2));raise SystemExit(1)
report=json.loads(result.stdout)
report['source_sha256']=hashlib.sha256(source).hexdigest()
(root/'evidence/v03/v33b2b1-egress-rehearsal.json').write_text(json.dumps(report,indent=2)+'\n')
print(json.dumps(report,indent=2))
raise SystemExit(not report['passed'])
