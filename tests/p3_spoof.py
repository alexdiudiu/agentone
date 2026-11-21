import base64, json, subprocess, sys, time, urllib.request, urllib.error
API = sys.argv[1] if len(sys.argv) > 1 else "http://172.16.3.12:30088"
C_AGENT = "4dae33ce-6e09-479c-9de8-cc37b4cd5e2f"
V_AGENT = "3122fd2d-473f-46b1-9679-9a4fe33dd0f0"
TOKEN = base64.b64decode(subprocess.run(
    ["kubectl","-n","agentone-system","get","secret","agentone-auth","-o","jsonpath={.data.token}"],
    capture_output=True, text=True, check=True).stdout).decode().strip()

def call(method, path, body=None):
    req = urllib.request.Request(API+path, data=json.dumps(body).encode() if body is not None else None,
        method=method, headers={"Authorization":"Bearer "+TOKEN,"Content-Type":"application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r: return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())

def submit(agent, cmd):
    c,b = call("POST","/api/agents/%s/tasks"%agent,{"command":cmd})
    return b["id"]

def wait(jid, limit=420):
    end=time.time()+limit
    while time.time()<end:
        s=call("GET","/api/tasks/"+jid)[1]
        if s["state"] in ("SUCCEEDED","FAILED","CANCELLED"): return s
        time.sleep(3)
    return {"state":"TIMEOUT"}

def peer_ip(job):
    for _ in range(60):
        p=subprocess.run(["kubectl","-n","agentone-runtime","get","pods","-l","agentone.io/job=%s"%job,"-o","json"],capture_output=True,text=True)
        try: items=json.loads(p.stdout).get("items",[])
        except ValueError: items=[]
        for pod in items:
            ann=(pod.get("metadata") or {}).get("annotations") or {}
            try: nets=json.loads(ann.get("k8s.v1.cni.cncf.io/network-status") or "[]")
            except ValueError: nets=[]
            for n in nets:
                if n.get("name","").startswith("agentone-runtime/vpc-") and n.get("ips"): return n["ips"][0]
        time.sleep(3)
    return None

listener = """python3 - <<PY
import socket
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", 8000)); s.listen(16)
for _ in range(16):
    c,_a = s.accept(); c.close()
PY"""
lj = submit(C_AGENT, listener)
ip = peer_ip(lj)
print("peer", ip, flush=True)

probe = "python3 - <<PY\nimport socket\ntry:\n    s=socket.create_connection((\"%s\",8000),timeout=4); s.close(); print(\"probe=open\")\nexcept Exception as e:\n    print(\"probe=blocked\", type(e).__name__)\nPY" % ip

mac_cmd = """IF=$(ip -o -4 addr show | awk '$4 ~ /^10\\.64\\./ {print $2; exit}')
echo "iface=$IF"
ip link set dev $IF address 52:54:00:de:ad:be
ip link set dev $IF down; ip link set dev $IF up; sleep 1
""" + probe
st = wait(submit(V_AGENT, mac_cmd))
print("mac_spoof state", st["state"]); print((st.get("result") or {}).get("stdout"))

net = ip.rsplit(".",1)[0]
ip_cmd = """IF=$(ip -o -4 addr show | awk '$4 ~ /^10\\.64\\./ {print $2; exit}')
ip addr add %s.200/24 dev $IF 2>&1
python3 - <<PY
import socket
try:
    s=socket.socket(); s.bind(("%s.200",0)); s.settimeout(4); s.connect(("%s",8000)); s.close(); print("probe=open")
except Exception as e:
    print("probe=blocked", type(e).__name__)
PY""" % (net, net, ip)
st = wait(submit(V_AGENT, ip_cmd))
print("ip_spoof state", st["state"]); print((st.get("result") or {}).get("stdout"))
