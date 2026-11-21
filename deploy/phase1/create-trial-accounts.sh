#!/bin/bash
# Create two developer accounts for real-browser acceptance.  Tokens are
# written to a root-only JSON file and never printed.
set -euo pipefail
export KUBECONFIG="${KUBECONFIG:-/root/.kube/config}"
base="${AGENTONE_BASE_URL:-http://172.16.3.14:30088}"
admin_token_file="${AGENTONE_ADMIN_TOKEN_FILE:-/root/agentone-phase1/admin-token}"
out="${AGENTONE_TRIAL_ACCOUNTS_FILE:-/root/agentone-phase1/trial-accounts.json}"
stamp="$(date +%Y%m%d%H%M%S)"
admin="$(cat "$admin_token_file")"
umask 077
python3 - "$base" "$admin" "$out" "$stamp" <<'PY'
import json, sys, urllib.request
base, admin, out, stamp = sys.argv[1:5]
items = []
for name in ("trial-a-" + stamp, "trial-b-" + stamp):
    body = json.dumps({"username": name, "role": "user"}).encode()
    req = urllib.request.Request(base.rstrip("/") + "/api/admin/users", data=body,
        method="POST", headers={"Content-Type": "application/json",
                                "Authorization": "Bearer " + admin})
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read())
    items.append({"username": data["username"], "token": data["token"],
                  "id": data["id"]})
open(out, "w").write(json.dumps(items, indent=2) + "\n")
print("trial accounts written to", out)
print("usernames:", ", ".join(item["username"] for item in items))
PY
chmod 600 "$out"
