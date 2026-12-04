import base64
import json
import subprocess
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:30091"
admin = base64.b64decode(subprocess.check_output(
    ["kubectl", "-n", "agentone-system", "get", "secret", "agentone-auth",
     "-o", "jsonpath={.data.token}"], text=True)).decode()


def req(method, path, body=None, token=admin):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(BASE + path, method=method, data=data,
        headers={"Authorization": "Bearer " + token,
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def ok(result, label):
    status, payload = result
    if status not in (200, 201):
        raise SystemExit("%s failed: %s %s" % (label, status, payload))
    return payload


def wait_turn(turn_id, token):
    detail = {}
    for _ in range(150):
        detail = ok(req("GET", "/api/turns/%s" % turn_id, None, token), "turn")
        if detail.get("state") in ("SUCCEEDED", "FAILED", "CANCELLED"):
            break
        time.sleep(2)
    return detail


def deploy(tok, name, draft):
    agent = ok(req("POST", "/api/agents",
                   {"name": name, "runtime_kind": "container", "spec": {}}, tok), "agent")
    ok(req("POST", "/api/agents/%s/draft" % agent["id"], draft, tok), "draft")
    version = ok(req("POST", "/api/agents/%s/versions" % agent["id"], {}, tok), "version")
    pub = ok(req("POST", "/api/agents/%s/publications" % agent["id"],
                 {"version_id": version["id"]}, tok), "publication")
    dep = ok(req("POST", "/api/agents/%s/deployments" % agent["id"],
                 {"publication_id": pub["id"], "name": name + " svc"}, tok), "deployment")
    return agent, dep


def cleanup(tok, agent, dep, session):
    req("POST", "/api/sessions/%s/close" % session, {}, tok)
    req("POST", "/api/deployments/%s/lifecycle" % dep, {"action": "offline"}, tok)
    for _ in range(10):
        status, _payload = req("POST", "/api/deployments/%s/lifecycle" % dep,
                               {"action": "delete"}, tok)
        if status in (200, 201):
            break
        time.sleep(3)
    req("POST", "/api/agents/%s/lifecycle" % agent, {"action": "offline"}, tok)
    req("POST", "/api/agents/%s/lifecycle" % agent, {"action": "delete"}, tok)


STAMP = time.strftime("%H%M%S")
user = ok(req("POST", "/api/admin/users",
              {"username": "stdbyo-" + STAMP, "role": "user"}), "user")
tok = user["token"]

std_agent, std_dep = deploy(tok, "std-" + STAMP, {
    "mode": "configured", "runtime_kind": "container",
    "system_prompt": "只回复 OK，不要调用工具。", "capabilities": {}})
std_session = ok(req("POST", "/api/deployments/%s/sessions" % std_dep["id"],
                     {"title": "standard"}, tok), "std session")
std_turn = ok(req("POST", "/api/sessions/%s/turns" % std_session["id"],
                  {"input": "回答 OK"}, tok), "std turn")
std_detail = wait_turn(std_turn["id"], tok)

BYO = '''
def execute(context, call):
    reply = call('model.call', messages=[{'role': 'user', 'content': '只回复 BYO-OK'}],
                 tools=[], system='')
    text = ''.join(b.get('text', '') for b in reply.get('content') or []
                   if b.get('type') == 'text').strip()
    return {'assistant_message': text or 'BYO-OK', 'result': {'byo': True}}
'''
byo_agent, byo_dep = deploy(tok, "byo-" + STAMP, {
    "mode": "byo", "runtime_kind": "container", "source": BYO,
    "capabilities": {}})
byo_session = ok(req("POST", "/api/deployments/%s/sessions" % byo_dep["id"],
                     {"title": "byo"}, tok), "byo session")
byo_turn = ok(req("POST", "/api/sessions/%s/turns" % byo_session["id"],
                  {"input": "BYO test"}, tok), "byo turn")
byo_detail = wait_turn(byo_turn["id"], tok)

print(json.dumps({
    "user": user["id"],
    "standard": {"state": std_detail.get("state"),
                 "reply": (std_detail.get("assistant_message") or "")[:80],
                 "loop": (std_detail.get("result") or {}).get("loop_mode"),
                 "error": (std_detail.get("error") or "")[:120]},
    "byo": {"state": byo_detail.get("state"),
            "reply": (byo_detail.get("assistant_message") or "")[:80],
            "result": (byo_detail.get("result") or {}),
            "error": (byo_detail.get("error") or "")[:120]},
}, ensure_ascii=False))
cleanup(tok, std_agent["id"], std_dep["id"], std_session["id"])
cleanup(tok, byo_agent["id"], byo_dep["id"], byo_session["id"])
