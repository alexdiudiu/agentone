"""Create synthetic preview resources through normal APIs.

Run inside a preview API environment. Keeps credentials in a private file,
prints no credentials, and leaves logical resources for lifecycle cleanup.
"""
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.request
import uuid
from agentone import config
from agentone.store import PlatformStore
from provider.task_ledger import Ledger

base = "http://127.0.0.1:8080"
widget_origin = os.environ.get("AGENTONE_WIDGET_ORIGIN", "http://localhost:32192")
owner_token = secrets.token_urlsafe(32)
ledger = Ledger(config.DB_DSN)
assert ledger.current_database() == "agentone_preview"
owner = PlatformStore(ledger).create_user(
    "poc-stream-" + uuid.uuid4().hex[:10], owner_token)

def request(method, path, body=None, token=owner_token, headers=None):
    req = urllib.request.Request(base + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as response:
        return json.load(response)

agent = request("POST", "/api/agents", {"name": "PoC stream probe", "runtime_kind": "container", "spec": {}})
aid = agent["id"]
request("POST", "/api/agents/" + aid + "/draft",
        {"mode": "configured", "runtime_kind": "container",
         "system_prompt": "Answer the user directly. Use no tools unless explicitly requested."})
version = request("POST", "/api/agents/" + aid + "/versions", {})
publication = request("POST", "/api/agents/" + aid + "/publications", {"version_id": version["id"]})
deployment = request("POST", "/api/agents/" + aid + "/deployments",
                     {"publication_id": publication["id"], "name": "PoC stream probe"})
app = request("POST", "/api/applications", {"name": "PoC stream probe"})
app_id = app["id"]
credential = request("POST", "/api/applications/" + app_id + "/credentials", {"label": "PoC stream probe"})
request("POST", "/api/applications/" + app_id + "/deployments", {"deployment_id": deployment["id"]})
request("PUT", "/api/applications/" + app_id + "/ui",
        {"title": "PoC stream probe", "allowed_origins": [widget_origin],
         "features": {"streaming": True, "uploads": True, "files": True}})
stamp = str(int(time.time()))
signature = hmac.new(credential["token"].encode(),
    (app_id + ":alice:" + stamp).encode(), hashlib.sha256).hexdigest()
headers = {"X-AgentOne-End-User": "alice", "X-AgentOne-Timestamp": stamp, "X-AgentOne-Signature": signature}
endpoint = "/v1/endpoints/" + deployment["id"]
session = request("POST", endpoint + "/sessions", {"title": "PoC stream probe"},
                  credential["token"], headers)
access = request("POST", endpoint + "/sessions/" + session["id"] + "/access-token", {},
                 credential["token"], headers)
widget = request("POST", endpoint + "/sessions/" + session["id"] + "/access-token",
                 {"widget_origin": widget_origin}, credential["token"], headers)
fixture = {"owner": owner, "owner_token": owner_token, "agent": aid,
           "app": app_id, "service": deployment["id"], "session": session["id"],
           "token": access["token"], "widget_token": widget["token"],
           "credential_id": credential["id"],
           "application_token": credential["token"]}
fd = os.open("/tmp/poc-stream-fixture.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as output:
    json.dump(fixture, output)
print("synthetic stream fixture created")
