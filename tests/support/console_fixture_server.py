"""Local synthetic console fixture; no production credentials or network calls."""
import http.server,json,pathlib,urllib.parse
ROOT=pathlib.Path(__file__).resolve().parents[2]/'agentone/web/console'
TOOLS=[dict(id='builtin-code',name='Code Interpreter',description='执行 Python 代码并生成文件',scope='builtin',state='ACTIVE',version_count=1,source='native'),dict(id='builtin-browser',name='Browser',description='受控浏览器与网页操作',scope='builtin',state='ACTIVE',version_count=1,source='native'),dict(id='11111111-1111-1111-1111-111111111111',name='expense-api',description='查询费用信息（仅定义）',scope='tenant',state='ACTIVE',version_count=1,source='native')]
MODELS=[dict(id='22222222-2222-2222-2222-222222222222',name='业务对话模型',provider='openai',model='internal-chat',model_kind='chat',base_url='https://model.example.invalid',state='ACTIVE',last_test_error=None)]
TEMPLATES=[dict(id='builtin-code-sandbox',name='builtin-code-sandbox',state='ACTIVE',capacity_revision=1,capacity_policy=dict(min_idle=0,max_instances=0,prewarm_enabled=False),capacity_applied=False,execution_enabled=True,versions=[dict(id='builtin-code-sandbox-v1',seq=1,runtime_kind='container',tool_kind='code',image='docker.io/agentone/code-tool:wp3-v1',resource_profile=dict(memory_limit='512Mi',memory_request='64Mi',cpu_limit='1',cpu_request='100m'),network_policy={},idle_ttl_seconds=0,checksum='synthetic-config-checksum')])]
class H(http.server.BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,obj,status=200):
  raw=json.dumps(obj,ensure_ascii=False).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
 def do_GET(self):
  p=urllib.parse.urlsplit(self.path).path
  if p=='/api/me':return self.send(dict(id='fixture-owner',username='体验核查（合成数据）',role='admin'))
  if p=='/api/model-status':return self.send(dict(configured=True,model='internal-chat'))
  if p=='/api/sandbox-templates':return self.send(dict(items=TEMPLATES))
  if p=='/api/mcp/servers':return self.send(dict(items=[],enabled=True))
  if p=='/api/tools':return self.send(dict(items=TOOLS))
  if p=='/api/model-connections':return self.send(dict(items=MODELS))
  if p=='/api/memory-instances':return self.send(dict(items=[dict(id='fixture-memory',name='办公助手记忆',engine='mem0',model_connection_id=MODELS[0]['id'],state='ACTIVE')]))
  if p.endswith('/impact'):return self.send(dict(resource_id=p.split('/')[-2],references=[],can_delete=True,active_sessions=0,release_pending=0))
  if p.startswith('/api/tools/'):
   tid=p.split('/')[3];t=next((t for t in TOOLS if t['id']==tid),None)
   if not t:return self.send(dict(error='not found'),404)
   if p.endswith('/stats'):return self.send(dict(window_days=7,invocations=dict(total=0,success=0,failed=0),audit=dict(total=0),tool_id=tid))
   if p.endswith('/versions'):return self.send(dict(items=[dict(id=tid+'-v1',tool_id=tid,seq=1,execution_mode='managed',tool_kind='code' if tid=='builtin-code' else 'browser' if tid=='builtin-browser' else 'custom',image='agentone/code-tool:wp3-v1',timeout_seconds=60,idle_ttl_seconds=0,approval_required=False,state='ACTIVE',resource_profile={},network_policy={},input_schema={})]))
   return self.send(t)
  if p.startswith('/api/'):return self.send(dict(items=[]))
  name={'/':'index.html','/next/app.js':'app.js','/next/styles.css':'styles.css'}.get(p)
  if not name:return self.send(dict(error='not found'),404)
  raw=(ROOT/name).read_bytes();self.send_response(200);self.send_header('Content-Type',{'index.html':'text/html','app.js':'text/javascript','styles.css':'text/css'}[name]);self.send_header('Cache-Control','no-store');self.end_headers();self.wfile.write(raw)
 def do_POST(self):
  n=int(self.headers.get('Content-Length','0'));body=json.loads(self.rfile.read(n) or b'{}')
  if self.path.endswith('/capacity'):
   t=TEMPLATES[0]
   if body.get('expected_revision')!=t['capacity_revision']:return self.send(dict(error='版本冲突'),409)
   t['capacity_revision']+=1;t['capacity_policy']=body['capacity_policy'];return self.send({**t,'capacity_applied':False})
  if self.path=='/api/tools':
   import uuid
   t=dict(id=str(uuid.uuid4()),name=body.get('name'),description=body.get('description'),scope='tenant',state='ACTIVE',version_count=0,source='native');TOOLS.append(t);return self.send(t,201)
  return self.send(dict(error='合成环境：此操作未连接后端'),409)
 do_DELETE=do_POST
 do_PUT=do_POST
if __name__=='__main__':http.server.ThreadingHTTPServer(('127.0.0.1',32160),H).serve_forever()
