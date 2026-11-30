import json, secrets, time, urllib.request, urllib.error, uuid
from agentone import config
from agentone.store import PlatformStore
from provider.task_ledger import Ledger
l=Ledger(config.DB_DSN)
assert l.current_database()=="agentone"
tok=secrets.token_urlsafe(32)
owner=PlatformStore(l).create_user("prod-smoke-"+uuid.uuid4().hex[:8], tok)
B="http://127.0.0.1:8080"
def req(m,p,b=None):
    r=urllib.request.Request(B+p,method=m,data=json.dumps(b).encode() if b is not None else None,
        headers={"Authorization":"Bearer "+tok,"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(r,timeout=180) as x: return x.status,json.load(x)
    except urllib.error.HTTPError as e: return e.code,json.loads(e.read() or b"{}")
def must(m,p,b=None):
    s,d=req(m,p,b)
    if s>=400: raise RuntimeError("%s %s -> %s %s"%(m,p,s,d))
    return d
agent=None; dep=None; ses=None; result={}
try:
    agent=must("POST","/api/agents",{"name":"prod-smoke","runtime_kind":"container","spec":{}})["id"]
    must("POST","/api/agents/%s/draft"%agent,{"mode":"configured","runtime_kind":"container","system_prompt":"Answer directly and briefly."})
    ver=must("POST","/api/agents/%s/versions"%agent,{})
    pub=must("POST","/api/agents/%s/publications"%agent,{"version_id":ver["id"]})
    dep=must("POST","/api/agents/%s/deployments"%agent,{"publication_id":pub["id"],"name":"prod-smoke"})["id"]
    ses=must("POST","/api/deployments/%s/sessions"%dep,{})["id"]
    t0=time.monotonic(); turn=must("POST","/api/sessions/%s/turns"%ses,{"input":"Say OK"})
    for _ in range(240):
        _,t=req("GET","/api/turns/"+turn["id"])
        if t.get("state") in ("SUCCEEDED","FAILED","CANCELLED"): break
        time.sleep(.5)
    job=(t.get("execution") or {}).get("job_id") or t.get("job_id")
    rel=None
    for _ in range(120):
        _,j=req("GET","/api/tasks/"+job)
        rel=j.get("release_state")
        if j.get("state") in ("SUCCEEDED","FAILED","CANCELLED") and rel in ("RELEASED","NONE"): break
        time.sleep(.5)
    result={"state":t.get("state"),"message":(t.get("assistant_message") or "")[:40],
            "ms":round((time.monotonic()-t0)*1000,1),"job_state":j.get("state"),"release":rel}
finally:
    cleanup=[]
    if ses: cleanup.append(("close_session",req("POST","/api/sessions/%s/close"%ses,{})[0]))
    if dep: cleanup.append(("deployment_offline",req("POST","/api/deployments/%s/lifecycle"%dep,{"action":"offline"})[0]))
    if dep: cleanup.append(("deployment_delete",req("DELETE","/api/deployments/%s"%dep)[0]))
    if agent: cleanup.append(("agent_offline",req("POST","/api/agents/%s/lifecycle"%agent,{"action":"offline"})[0]))
    if agent: cleanup.append(("agent_delete",req("DELETE","/api/agents/%s"%agent)[0]))
    result.update({"owner":owner,"agent":agent,"deployment":dep,"session":ses,
                   "cleanup":cleanup})
print(json.dumps(result))
