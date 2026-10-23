"""Dependency-free HTTP harness for ASGI boundary tests, never used in production."""
import http.cookiejar,json,socket,threading,time,urllib.error,urllib.request
import uvicorn

class Result:
 def __init__(self,status,data,headers):self.status_code,self.data,self.headers=status,data,headers
 def json(self):return json.loads(self.data)

class Cookies:
 def __init__(self,client):self.client=client
 def set(self,name,value,path='/'):self.client.cookie=name+'='+value

class Client:
 def __init__(self,app,base_url=None):
  sock=socket.socket();sock.bind(('127.0.0.1',0));self.port=sock.getsockname()[1]
  self.server=uvicorn.Server(uvicorn.Config(app,log_level='critical',lifespan='off'))
  self.thread=threading.Thread(target=self.server.run,kwargs={'sockets':[sock]},daemon=True);self.thread.start()
  for _ in range(100):
   if self.server.started:break
   time.sleep(.01)
  else:raise RuntimeError('Test server failed')
  self.cookie='';self.cookies=Cookies(self);self.host='localhost:18180' if base_url else None
 def close(self):self.server.should_exit=True;self.thread.join(3)
 def request(self,method,path,json_body=None,headers=None):
  h=dict(headers or {})
  if self.cookie:h['Cookie']=self.cookie
  if self.host:h['Host']=self.host
  data=json.dumps(json_body).encode() if json_body is not None else None
  if data is not None:h.setdefault('Content-Type','application/json')
  req=urllib.request.Request('http://127.0.0.1:'+str(self.port)+path,data=data,headers=h,method=method)
  try:
   with urllib.request.urlopen(req,timeout=5) as r:return Result(r.status,r.read(),r.headers)
  except urllib.error.HTTPError as e:return Result(e.code,e.read(),e.headers)
 def get(self,path,headers=None):return self.request('GET',path,headers=headers)
 def post(self,path,json=None,headers=None):return self.request('POST',path,json,headers)
