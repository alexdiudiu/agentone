import base64, json, subprocess, sys, time, urllib.request, urllib.error
API = sys.argv[1] if len(sys.argv) > 1 else "http://172.16.3.12:30088"
AGENT = "4dae33ce-6e09-479c-9de8-cc37b4cd5e2f"
TOKEN = base64.b64decode(subprocess.run(
    ["kubectl","-n","agentone-system","get","secret","agentone-auth","-o","jsonpath={.data.token}"],
    capture_output=True, text=True, check=True).stdout).decode().strip()
def call(m,p,b=None):
    r=urllib.request.Request(API+p,data=json.dumps(b).encode() if b is not None else None,method=m,
        headers={"Authorization":"Bearer "+TOKEN,"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(r,timeout=30) as x: return json.loads(x.read())
    except urllib.error.HTTPError as e: return json.loads(e.read())
cmd = """python3 - <<PY
import os, urllib.request, urllib.error
base=os.environ["AGENTONE_DATA_URL"]; tok=os.environ["AGENTONE_DATA_TOKEN"]; p=os.environ["AGENTONE_DATA_PREFIX"]
def req(m,path,data=None):
    r=urllib.request.Request(base+path,data=data,method=m,headers={"Authorization":"Bearer "+tok})
    try:
        with urllib.request.urlopen(r,timeout=20) as x: return x.status, x.read()[:60]
    except urllib.error.HTTPError as e: return e.code, e.read()[:60]
    except Exception as e: return "exc", type(e).__name__
print("own_put", req("PUT","/api/files/"+p+"note.txt", b"hello"))
print("own_get", req("GET","/api/files/"+p+"note.txt"))
print("other_put", req("PUT","/api/files/agents/other/x.txt", b"x"))
print("list", req("GET","/api/files"))
PY"""
j=call("POST","/api/agents/%s/tasks"%AGENT,{"command":cmd})
print("job",j)
for _ in range(60):
    s=call("GET","/api/tasks/"+j["id"])
    if s["state"] in ("SUCCEEDED","FAILED","CANCELLED"): break
    time.sleep(3)
print("state",s["state"]); print((s.get("result") or {}).get("stdout") or s.get("last_error"))
