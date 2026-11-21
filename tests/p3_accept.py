#!/usr/bin/env python3
"""P3 batch acceptance driver.

Runs on a cluster node (kubectl available).  Creates a fresh VPC, a Container
agent and a VM agent on it, then verifies: cross-runtime reachability after an
explicit grant, pre-grant isolation, egress/mgmt/storage blocking from both
runtimes, MAC anti-spoofing, and workload-credential prefix enforcement.

Usage: python3 p3_accept.py <api-base-url>
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = sys.argv[1] if len(sys.argv) > 1 else "http://172.16.3.12:30088"
KUBECTL = ["kubectl"]
TOKEN = subprocess.run(
    ["kubectl", "-n", "agentone-system", "get", "secret", "agentone-auth",
     "-o", "jsonpath={.data.token}"],
    capture_output=True, text=True, check=True).stdout
import base64
TOKEN = base64.b64decode(TOKEN).decode().strip()
HDR = {"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"}


def call(method, path, body=None, token=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method,
                                  headers={"Authorization": "Bearer " + (token or TOKEN),
                                           "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            try:
                return r.status, json.loads(raw)
            except ValueError:
                return r.status, raw
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except ValueError:
            return exc.code, raw


def submit(agent_id, command, token=None):
    code, body = call("POST", "/api/agents/%s/tasks" % agent_id,
                      {"command": command}, token=token)
    if code != 201:
        raise RuntimeError("submit failed %s %s" % (code, body))
    return body["id"]


def wait_task(job_id, timeout=420):
    deadline = time.time() + timeout
    while time.time() < deadline:
        code, body = call("GET", "/api/tasks/%s" % job_id)
        if body.get("state") in ("SUCCEEDED", "FAILED", "CANCELLED"):
            return body
        time.sleep(3)
    return {"state": "TIMEOUT"}


def create_agent(name, kind, spec=None, vpc_id=None):
    body = {"name": name, "runtime_kind": kind, "spec": spec or {}}
    if vpc_id:
        body["vpc_id"] = vpc_id
    code, out = call("POST", "/api/agents", body)
    if code != 201:
        raise RuntimeError("agent create failed %s %s" % (code, out))
    return out["id"]


def pod_net1_ip(job_id):
    for _ in range(60):
        p = subprocess.run(
            KUBECTL + ["-n", "agentone-runtime", "get", "pods",
                       "-l", "agentone.io/job=%s" % job_id, "-o", "json"],
            capture_output=True, text=True)
        try:
            items = json.loads(p.stdout).get("items", [])
        except ValueError:
            items = []
        for pod in items:
            ann = (pod.get("metadata") or {}).get("annotations") or {}
            try:
                nets = json.loads(ann.get("k8s.v1.cni.cncf.io/network-status") or "[]")
            except ValueError:
                nets = []
            for net in nets:
                if net.get("name", "").startswith("agentone-runtime/vpc-"):
                    ips = net.get("ips") or []
                    if ips:
                        return ips[0]
        time.sleep(3)
    return None


def show(label, body):
    out = (body.get("result") or {})
    print("--- %s state=%s exit=%s" % (label, body.get("state"),
                                       out.get("exit_code")), flush=True)
    text = out.get("stdout") or out.get("stderr") or body.get("last_error") or ""
    print(text.strip()[-1200:], flush=True)


def main():
    print("== allocate VPC", flush=True)
    code, vpc = call("POST", "/api/vpcs", {"name": "p3-final"})
    if code != 201:
        raise SystemExit("vpc allocate failed %s %s" % (code, vpc))
    vpc_id, cidr = vpc["id"], vpc["cidr"]
    print("vpc=%s vlan=%s cidr=%s" % (vpc_id, vpc["vlan"], cidr), flush=True)
    for _ in range(40):
        code, listing = call("GET", "/api/vpcs")
        mine = [v for v in listing.get("items", []) if v["id"] == vpc_id]
        if mine and mine[0].get("ready"):
            break
        time.sleep(3)
    else:
        raise SystemExit("VPC dataplane not ready")

    print("== create agents", flush=True)
    c_agent = create_agent("p3-c", "container",
                           {"image": "agentone/phase1:p3-full-v2"}, vpc_id)
    v_agent = create_agent("p3-vm", "vm", {}, vpc_id)
    print("container=%s vm=%s" % (c_agent, v_agent), flush=True)

    print("== peer container (TCP listener on 8000)", flush=True)
    listener = ("""python3 - <<PY
import socket
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", 8000)); s.listen(16)
for _ in range(16):
    c,_a = s.accept(); c.close()
PY""")
    peer_job = submit(c_agent, listener)
    peer_ip = pod_net1_ip(peer_job)
    print("peer_ip=%s" % peer_ip, flush=True)
    if not peer_ip:
        raise SystemExit("peer did not attach to VPC")

    def probe_cmd(ip, port=8000):
        return ("""python3 - <<PY
import socket
try:
    s=socket.create_connection(("%s",%d),timeout=4); s.close(); print("probe=open")
except Exception as e:
    print("probe=blocked", type(e).__name__)
PY""" % (ip, port))

    def vm(cmd, label):
        jid = submit(v_agent, cmd)
        body = wait_task(jid)
        show(label, body)
        return (body.get("result") or {}).get("exit_code")

    print("== pre-grant isolation (VM -> peer)", flush=True)
    vm(probe_cmd(peer_ip), "pre-grant probe")

    print("== grant both directions", flush=True)
    call("POST", "/api/vpcs/%s/grants" % vpc_id,
         {"src_agent_id": c_agent, "dst_agent_id": v_agent})
    call("POST", "/api/vpcs/%s/grants" % vpc_id,
         {"src_agent_id": v_agent, "dst_agent_id": c_agent})
    time.sleep(10)

    print("== post-grant reachability", flush=True)
    vm(probe_cmd(peer_ip), "post-grant probe")

    print("== VM bypass checks", flush=True)
    cmd = r'''python3 - <<PY
import os, socket, ssl, http.client
for k in ("HTTP_PROXY","HTTPS_PROXY","http_proxy","https_proxy"):
    os.environ.pop(k, None)
def tcp(host, port, timeout=6):
    try:
        s=socket.create_connection((host,port),timeout=timeout); s.close(); return "open"
    except Exception as e:
        return type(e).__name__
def tls_ip(ip, host, port=443, timeout=6):
    try:
        c=http.client.HTTPSConnection(ip,port,timeout=timeout,context=ssl._create_unverified_context())
        c.request("GET","/",headers={"Host":host}); return c.getresponse().status
    except Exception as e:
        return type(e).__name__
print("internet_ipv4", tls_ip("151.101.0.223","pypi.org"))
print("mgmt_api", tcp("172.16.3.11",6443))
print("storage", tcp("10.34.3.11",3300))
print("ipv6", tcp("2400:3200::1",443,4))
PY'''
    vm(cmd, "vm bypass")

    print("== VM MAC spoof", flush=True)
    net = peer_ip.rsplit(".", 1)[0]
    cmd = ("""IF=$(ip -o -4 addr show | awk '$4 ~ /^10\\.64\\./ {print $2; exit}')
echo "iface=$IF"
ip link set dev $IF address 52:54:00:de:ad:be; ip link set dev $IF down; ip link set dev $IF up; sleep 1
""" + probe_cmd(peer_ip))
    vm(cmd, "vm spoofed mac probe")

    print("== VM IP spoof (second address, same MAC)", flush=True)
    cmd = ("""IF=$(ip -o -4 addr show | awk '$4 ~ /^10\\.64\\./ {print $2; exit}')
ip addr add %s.200/24 dev $IF 2>&1
python3 - <<PY
import socket
try:
    s=socket.socket(); s.bind(("%s.200",0)); s.settimeout(4)
    s.connect(("%s",8000)); s.close(); print("probe=open")
except Exception as e:
    print("probe=blocked", type(e).__name__)
PY""" % (net, net, peer_ip))
    vm(cmd, "vm spoofed ip probe")

    print("== container peer: bypass + spoof capability", flush=True)
    cmd = r'''python3 - <<PY
import os, socket
def tcp(host, port, timeout=6):
    try:
        s=socket.create_connection((host,port),timeout=timeout); s.close(); return "open"
    except Exception as e:
        return type(e).__name__
print("mgmt_api", tcp("172.16.3.11",6443))
print("storage", tcp("10.34.3.11",3300))
print("internet", tcp("151.101.0.223",443))
print("ipv6", tcp("2400:3200::1",443,4))
print("mac_change", os.system("ip link set dev net1 address 52:54:00:de:ad:be 2>/dev/null"))
PY'''
    jid = submit(c_agent, cmd)
    show("container bypass", wait_task(jid))

    print("== workload credentials", flush=True)
    cmd = r'''python3 - <<PY
import json, os, urllib.request, urllib.error
url=os.environ["AGENTONE_DATA_URL"]; tok=os.environ["AGENTONE_DATA_TOKEN"]
prefix=os.environ["AGENTONE_DATA_PREFIX"]
def req(method, path, data=None):
    r=urllib.request.Request(url+path, data=data, method=method,
        headers={"Authorization":"Bearer "+tok})
    try:
        with urllib.request.urlopen(r, timeout=15) as x: return x.status, x.read()[:80]
    except urllib.error.HTTPError as e: return e.code, e.read()[:80]
print("prefix", prefix)
print("own_put", req("PUT", "/api/objects/"+prefix+"hello.txt", b"hi"))
print("own_get", req("GET", "/api/objects/"+prefix+"hello.txt"))
print("other_put", req("PUT", "/api/objects/agents/other-agent/x", b"x"))
print("other_get", req("GET", "/api/objects/agents/other-agent/x"))
print("list_default", req("GET", "/api/objects"))
print("agents_api", req("GET", "/api/agents"))
PY'''
    jid = submit(c_agent, cmd)
    show("workload credentials", wait_task(jid))

    print("== second VPC isolation", flush=True)
    code, vpc2 = call("POST", "/api/vpcs", {"name": "p3-final-2"})
    c2 = create_agent("p3-c2", "container",
                      {"image": "agentone/phase1:p3-full-v2"}, vpc2["id"])
    jid = submit(c2, probe_cmd(peer_ip))
    show("cross-vpc ping", wait_task(jid))

    print("== done vpc=%s vpc2=%s" % (vpc_id, vpc2["id"]), flush=True)


if __name__ == "__main__":
    main()
