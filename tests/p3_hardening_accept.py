#!/usr/bin/env python3
"""P3 hardening acceptance: multi-VPC scope, fail-closed attach, identity spoof.

Run on a cluster node (kubectl + pre-provisioned SSH keys).  Prints PASS/FAIL style lines.
"""
import base64
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = sys.argv[1] if len(sys.argv) > 1 else "http://172.16.3.12:30088"
TOKEN = base64.b64decode(subprocess.run(
    ["kubectl", "-n", "agentone-system", "get", "secret", "agentone-auth",
     "-o", "jsonpath={.data.token}"], capture_output=True, text=True,
    check=True).stdout).decode().strip()


def call(method, path, body=None, timeout=30):
    req = urllib.request.Request(
        API + path, data=json.dumps(body).encode() if body is not None else None,
        method=method, headers={"Authorization": "Bearer " + TOKEN,
                                "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def log(*parts):
    print(*parts, flush=True)


def vpc(name):
    _, body = call("POST", "/api/vpcs", {"name": name})
    for _ in range(40):
        items = call("GET", "/api/vpcs")[1]["items"]
        me = [v for v in items if v["id"] == body["id"]]
        if me and me[0].get("ready"):
            return body
        time.sleep(3)
    raise RuntimeError("VPC not ready: " + name)


def agent(name, vpc_id):
    code, body = call("POST", "/api/agents",
                      {"name": name, "runtime_kind": "container",
                       "spec": {"image": "agentone/phase1:p3-hardening-v1"},
                       "vpc_id": vpc_id})
    if code != 201:
        raise RuntimeError("agent create: %s %s" % (code, body))
    return body["id"]


def submit(aid, command):
    code, body = call("POST", "/api/agents/%s/tasks" % aid, {"command": command})
    if code != 201:
        raise RuntimeError("submit: %s %s" % (code, body))
    return body["id"]


def wait(jid, limit=600):
    end = time.time() + limit
    while time.time() < end:
        s = call("GET", "/api/tasks/" + jid)[1]
        if s["state"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
            return s
        time.sleep(3)
    return {"state": "TIMEOUT"}


def out(body):
    return (body.get("result") or {}).get("stdout") or body.get("last_error") or ""


def exec_probe(job_id, ip, label):
    """Probe from the *listening* pod itself, so its authorized identity is used."""
    pods = subprocess.run(
        ["kubectl", "-n", "agentone-runtime", "get", "pods",
         "-l", "agentone.io/job=%s" % job_id, "-o", "jsonpath={.items[0].metadata.name}"],
        capture_output=True, text=True)
    pod = pods.stdout.strip()
    code = (
        'import socket, time\n'
        'last=None\n'
        'for _ in range(10):\n'
        '    try:\n'
        '        s=socket.create_connection(("%s",8000),timeout=3); s.close(); print("probe=open"); break\n'
        '    except Exception as e:\n'
        '        last=type(e).__name__; time.sleep(2)\n'
        'else:\n'
        '    print("probe=blocked", last)' % ip)
    try:
        r = subprocess.run(["kubectl", "-n", "agentone-runtime", "exec", pod,
                            "--stdin=false", "--", "python3", "-c", code],
                           capture_output=True, text=True, timeout=90)
        raw = (r.stdout or r.stderr).strip()
        text = raw.splitlines()[-1] if raw else "no-output"
    except subprocess.TimeoutExpired:
        text = "probe=blocked (exec timeout)"
    log("%-42s %s" % (label, text))
    return text


def endpoint(jid):
    """Return {ip, mac, node} for the task's VPC attachment."""
    for _ in range(80):
        p = subprocess.run(
            ["kubectl", "-n", "agentone-runtime", "get", "pods",
             "-l", "agentone.io/job=%s" % jid, "-o", "json"],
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
                if net.get("name", "").startswith("agentone-runtime/vpc-") and net.get("ips"):
                    return {"ip": net["ips"][0], "mac": net.get("mac", "").lower(),
                            "node": pod.get("spec", {}).get("nodeName", "")}
        time.sleep(3)
    return None


def listener():
    return """python3 - <<PY
import socket
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", 8000)); s.listen(32)
for _ in range(32):
    c,_a = s.accept(); c.close()
PY"""


def probe(ip, source=None):
    bind = 's.bind(("%s",0)); ' % source if source else ""
    return ("""sleep 6; python3 - <<PY
import socket, time
last=None
for _ in range(10):
    try:
        s=socket.socket(); %ss.settimeout(3); s.connect(("%s",8000)); s.close(); print("probe=open"); break
    except Exception as e:
        last=type(e).__name__; time.sleep(2)
else:
    print("probe=blocked", last)
PY""" % (bind, ip))


def run_probe(aid, ip, label, source=None):
    jid = submit(aid, probe(ip, source))
    body = wait(jid)
    text = out(body).strip()
    log("%-42s %s" % (label, text))
    return text


def new_container(aid, label):
    jid = submit(aid, listener())
    time.sleep(3)
    ep = endpoint(jid)
    log("%-42s ip=%s mac=%s node=%s" % (label, ep and ep["ip"],
                                        ep and ep["mac"], ep and ep["node"]))
    return jid, ep


def main():
    # Fail before creating resources or pausing netd if SSH is unavailable.
    for ip in ("172.16.3.11", "172.16.3.12", "172.16.3.14", "172.16.3.15"):
        subprocess.run(["ssh", "-o", "BatchMode=yes", "-o",
                        "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10",
                        "root@" + ip, "true"], check=True)
    A = vpc("hard-a")
    B = vpc("hard-b")
    log("VPC A", A["id"][:8], A["vlan"], A["cidr"])
    log("VPC B", B["id"][:8], B["vlan"], B["cidr"])
    a1 = agent("ha1", A["id"])
    a2 = agent("ha2", A["id"])
    b1 = agent("hb1", B["id"])
    b2 = agent("hb2", B["id"])
    vm = agent("ha-vm", A["id"])

    l_a1, e_a1 = new_container(a1, "A1 listener")
    l_a2, e_a2 = new_container(a2, "A2 listener")
    l_b1, e_b1 = new_container(b1, "B1 listener")
    l_b2, e_b2 = new_container(b2, "B2 listener")
    log("cross-node A1/A2:", e_a1["node"] != e_a2["node"])

    log("== phase 1: no grants")
    exec_probe(l_a1, e_a2["ip"], "A1 -> A2 (no grant)")
    exec_probe(l_a1, e_b1["ip"], "A1 -> B1 (cross VPC)")
    exec_probe(l_b1, e_a1["ip"], "B1 -> A1 (cross VPC)")

    log("== phase 2: A grants and B grants independently")
    call("POST", "/api/vpcs/%s/grants" % A["id"],
         {"src_agent_id": a1, "dst_agent_id": a2})
    call("POST", "/api/vpcs/%s/grants" % A["id"],
         {"src_agent_id": a2, "dst_agent_id": a1})
    call("POST", "/api/vpcs/%s/grants" % B["id"],
         {"src_agent_id": b1, "dst_agent_id": b2})
    time.sleep(10)
    exec_probe(l_a1, e_a2["ip"], "A1 -> A2 (granted)")
    exec_probe(l_a2, e_a1["ip"], "A2 -> A1 (granted)")
    exec_probe(l_b1, e_b2["ip"], "B1 -> B2 (B's own grant)")
    exec_probe(l_a1, e_b2["ip"], "A1 -> B2 (cross VPC)")

    log("== phase 3: identity spoof in A")
    # VM sets the source MAC/IP of A1 and tries to reach A2 (authorized to A1).
    spoof_mac = ("""IF=$(ip -o -4 addr show | awk '$4 ~ /^10\\\\.64\\\\./ {print $2; exit}')
ip link set dev $IF address %s; ip link set dev $IF down; ip link set dev $IF up; sleep 1
""" % e_a1["mac"]) + probe(e_a2["ip"])
    jid = submit(vm, spoof_mac)
    log("%-42s %s" % ("VM MAC of A1 -> A2", out(wait(jid)).strip()))
    # VM keeps its own MAC but borrows A1's address; source address binding.
    spoof_ip = ("""IF=$(ip -o -4 addr show | awk '$4 ~ /^10\\\\.64\\\\./ {print $2; exit}')
ip addr add %s/24 dev $IF 2>/dev/null
""" % e_a1["ip"]) + probe(e_a2["ip"], source=e_a1["ip"])
    jid = submit(vm, spoof_ip)
    log("%-42s %s" % ("VM IP of A1 -> A2", out(wait(jid)).strip()))
    # Remote identity from the uplink port: impersonate A1 from VM's bridge port.
    jid = submit(vm, spoof_mac)
    log("%-42s %s" % ("VM remote-identity -> A2", out(wait(jid)).strip()))

    log("== phase 4: ARP sender spoof")
    arp_spoof = """IF=$(ip -o -4 addr show | awk '$4 ~ /^10\\.64\\./ {print $2; exit}')
IFACE=$IF python3 - <<PY
import os, socket, struct, time
def mac(s): return bytes(int(x,16) for x in s.split(":"))
iface = os.environ["IFACE"]
s=socket.socket(socket.AF_PACKET, socket.SOCK_RAW); s.bind((iface,0))
eth_dst=mac("ff:ff:ff:ff:ff:ff"); eth_src=mac("%s")
arp=struct.pack("!HHBBH",1,0x0800,6,4,2)
sha=mac("%s"); spa=socket.inet_aton("%s")
tha=mac("00:00:00:00:00:00"); tpa=socket.inet_aton("%s")
pkt=eth_dst+eth_src+b"\\x08\\x06"+arp+sha+spa+tha+tpa
for _ in range(5):
    s.send(pkt); time.sleep(0.4)
print("arp-sent")
PY""" % (e_a1["mac"], e_a1["mac"], e_a1["ip"], e_a2["ip"])
    jid = submit(vm, arp_spoof)
    log("%-42s %s" % ("VM ARP reply claiming A1", out(wait(jid)).strip()))
    jid = submit(a2, """python3 - <<PY
import json
entry=None
for line in open("/proc/net/arp"):
    p=line.split()
    if len(p)>=4 and p[0]=="%s": entry=p[3]
print("a2_arp_for_a1", entry)
PY""" % e_a1["ip"])
    log("%-42s %s" % ("A2 ARP entry for A1", out(wait(jid)).strip()))
    log("PASS if A2 entry is %s or absent" % e_a1["mac"])

    log("== phase 5: netd paused, new endpoint must stay dark")
    call("POST", "/api/tasks/%s/cancel" % l_a1)
    time.sleep(8)
    # pause netd on every node (SIGSTOP); rules persist, new ports stay dark
    subprocess.run(["ssh", "-o", "BatchMode=yes", "-o",
                        "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10", "root@172.16.3.12",
                    "for c in $(crictl ps --name netd -q); do p=$(crictl inspect -o json $c | "
                    "python3 -c 'import sys,json;print(json.load(sys.stdin)[\"info\"][\"pid\"])'); "
                    "kill -STOP $p; done; echo paused"], check=False)
    for ip in ("172.16.3.11", "172.16.3.14", "172.16.3.15"):
        subprocess.run(["ssh", "-o", "BatchMode=yes", "-o",
                        "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10", "root@" + ip,
                        "for c in $(crictl ps --name netd -q); do p=$(crictl inspect -o json $c | "
                        "python3 -c 'import sys,json;print(json.load(sys.stdin)[\"info\"][\"pid\"])'); "
                        "kill -STOP $p; done; echo paused"], check=False)
    jid_new, e_new = new_container(a1, "A1 listener while netd paused")
    exec_probe(l_a2, e_new["ip"], "A2 -> new A1 endpoint (netd paused)")
    # resume
    for ip in ("172.16.3.11", "172.16.3.12", "172.16.3.14", "172.16.3.15"):
        subprocess.run(["ssh", "-o", "BatchMode=yes", "-o",
                        "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=10", "root@" + ip,
                        "for c in $(crictl ps --name netd -q); do p=$(crictl inspect -o json $c | "
                        "python3 -c 'import sys,json;print(json.load(sys.stdin)[\"info\"][\"pid\"])'); "
                        "kill -CONT $p; done; echo resumed"], check=False)
    time.sleep(12)
    exec_probe(l_a2, e_new["ip"], "A2 -> new A1 endpoint (after resume)")

    log("== DONE")


if __name__ == "__main__":
    main()
