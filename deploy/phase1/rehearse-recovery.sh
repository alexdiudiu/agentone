#!/usr/bin/env bash
# Run on an AgentOne control node with the three images already in Podman.
# All databases and API listeners live in one temporary, network-isolated sandbox.
set -euo pipefail
if [[ $# != 3 ]]; then
    echo "Usage: $0 <postgres-image> <prior-api-image> <candidate-api-image>" >&2
    exit 2
fi

base=/data/agentone-artifacts
[[ "$(findmnt -n -M "$base" -o FSTYPE)" == ceph ]]
for image in "$@"; do podman image exists "$image"; done
pg_image=$(podman image inspect "$1" --format '{{.Id}}')
prior=$(podman image inspect "$2" --format '{{.Id}}')
candidate=$(podman image inspect "$3" --format '{{.Id}}')
dir=$(mktemp -d "$base/agentone-v71-recovery.XXXXXXXX")
chmod 700 "$dir"
run_id=${dir##*.}
pg="agentone-v71-pg-$run_id"
api="agentone-v71-api-$run_id"
worker="agentone-v71-worker-$run_id"
reconciler="agentone-v71-reconciler-$run_id"
receiver="agentone-v71-receiver-$run_id"
source_db=v71_source_test
restore_db=v71_restore_test
printf 'Evidence directory %s\n' "$dir"
printf 'postgres=%s\nprior=%s\ncandidate=%s\n' "$pg_image" "$prior" "$candidate" > "$dir/images.txt"
cleanup() {
    status=$?
    trap - EXIT
    # The API joins the database container's network namespace. Remove the
    # dependent before removing its namespace owner.
    for container in "$api" "$worker" "$reconciler" "$receiver" "$pg"; do
        if podman container exists "$container"; then
            if ! podman rm -f "$container" >/dev/null; then
                echo "FAIL could not remove rehearsal container $container" >&2
                exit 1
            fi
        fi
        if podman container exists "$container"; then
            echo "FAIL rehearsal container remains: $container" >&2
            exit 1
        fi
    done
    echo 'PASS rehearsal containers removed'
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

podman run -d --name "$pg" --network none --tmpfs /var/lib/postgresql/data:rw,size=512m \
    -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB="$source_db" "$pg_image" >/dev/null
psql() {
    podman exec "$pg" psql -h 127.0.0.1 -U postgres -v ON_ERROR_STOP=1 "$@"
}
for _ in $(seq 30); do
    if psql -d postgres -Atc 'SELECT 1' >/dev/null 2>&1; then break; fi
    sleep 1
done
psql -d postgres -c 'CREATE ROLE agentone_app NOLOGIN;' >/dev/null

cat > "$dir/api.py" <<'PY'
from agentone import api

# Prevent isolated API startup from trying to reach a Kubernetes cluster.
api.FileWorkspace = object
api.main()
PY
cat > "$dir/probe.py" <<'PY'
import json
import sys
import urllib.error
import urllib.request

token = "synthetic-v71-admin"
mode = sys.argv[1]
def request(path, payload=None, expected=200):
    headers = {"Content-Type": "application/json"}
    if path.startswith("/api/"):
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        "http://127.0.0.1:8080" + path,
        data=None if payload is None else json.dumps(payload).encode(),
        headers=headers)
    try:
        response = urllib.request.urlopen(req, timeout=4)
    except urllib.error.HTTPError as exc:
        response = exc
    with response:
        assert response.status == expected, (path, response.status, expected)
        return json.load(response)

request("/health")
request("/ready", expected=503 if mode == "fault" else 200)
if mode in ("ready", "fault"):
    sys.exit(0)
if mode == "seed":
    agent = request("/api/agents", {"name":"v71-restore-fixture","runtime_kind":"container"}, 201)
    root = "/api/agents/" + agent["id"]
    request(root + "/draft", {"mode":"configured","system_prompt":"Synthetic recovery fixture"})
    version = request(root + "/versions", {}, 201)
    publication = request(root + "/publications", {"version_id":version["id"]}, 201)
    service = request(root + "/deployments", {"publication_id":publication["id"],"name":"v71-restore-service"}, 201)
    session = request("/api/deployments/" + service["id"] + "/sessions", {"title":"v71-restore-session"}, 201)
    print(json.dumps({"agent":agent["id"],"version":version["id"],"publication":publication["id"],
                      "service":service["id"],"session":session["id"]}))
else:
    with open("/rehearsal/fixture.json") as f:
        ids = json.load(f)
    agent = request("/api/agents/" + ids["agent"])
    service = request("/api/deployments/" + ids["service"])
    session = request("/api/sessions/" + ids["session"])
    assert agent["name"] == "v71-restore-fixture"
    assert service["active_version_id"] == ids["version"]
    assert session["version_id"] == ids["version"] and session["state"] == "ACTIVE"
PY

cat > "$dir/receiver.py" <<'PY'
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

class Receiver(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/alerts":
            self.send_error(404)
            return
        event = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with open("/rehearsal/received-alerts.jsonl", "a") as target:
            target.write(json.dumps(event) + "\n")
        self.send_response(202)
        self.end_headers()

HTTPServer(("127.0.0.1", 8081), Receiver).serve_forever()
PY

cat > "$dir/notify.py" <<'PY'
import json
import sys
import urllib.error
import urllib.request

expected = int(sys.argv[1])
try:
    with urllib.request.urlopen("http://127.0.0.1:8080/ready", timeout=4) as result:
        status = result.status
except urllib.error.HTTPError as exc:
    status = exc.code
assert status == expected
event = {"signal": "api_readiness", "state": "firing" if status == 503 else "resolved",
         "http": status}
request = urllib.request.Request("http://127.0.0.1:8081/alerts",
                                 data=json.dumps(event).encode(),
                                 headers={"Content-Type": "application/json"})
with urllib.request.urlopen(request, timeout=4) as response:
    assert response.status == 202
PY

start_api() {
    local image=$1 database=$2 phase=$3
    podman run -d --name "$api" --network "container:$pg" -v "$dir:/rehearsal:ro" \
        -e AGENTONE_ADMIN_TOKEN=synthetic-v71-admin \
        -e "AGENTONE_DB_DSN=postgresql://postgres@127.0.0.1:5432/$database" \
        "$image" python /rehearsal/api.py >/dev/null
    for _ in $(seq 45); do
        if podman exec "$api" python /rehearsal/probe.py ready >/dev/null 2>&1; then
            echo "PASS $phase ready"
            return
        fi
        sleep 1
    done
    podman logs "$api" > "$dir/$phase.log" 2>&1
    echo "FAIL $phase startup" >&2
    return 1
}
stop_api() { podman rm -f "$api" >/dev/null; }
probe() { podman exec "$api" python /rehearsal/probe.py "$1"; }

start_workers() {
    local image=$1 database=$2 phase=$3 role container
    for role in worker reconciler; do
        container="agentone-v71-$role-$run_id"
        podman run -d --name "$container" --network "container:$pg" \
            -e "AGENTONE_DB_DSN=postgresql://postgres@127.0.0.1:5432/$database" \
            "$image" python -m agentone.worker "$role" >/dev/null
    done
    local ready=
    for _ in $(seq 40); do
        # Both processes must have completed startup and opened a connection to
        # the restored database. A probe outside the cluster uses actual DB
        # clients, while the exercise deliberately leaves the queue empty.
        if [[ "$(podman inspect "$worker" "$reconciler" --format '{{.State.Running}} {{.Image}}')" \
                == "$(printf 'true %s\ntrue %s' "$image" "$image")" ]] \
            && [[ "$(psql -d postgres -Atc "SELECT count(*) FROM pg_stat_activity WHERE datname='$database';")" -ge 3 ]] \
            && [[ "$(podman logs "$worker" 2>&1)" == *"worker "*" started"* ]] \
            && [[ "$(podman logs "$reconciler" 2>&1)" == *"reconciler started"* ]]; then
            ready=yes
            break
        fi
        sleep 1
    done
    podman logs "$worker" > "$dir/$phase-worker.log" 2>&1
    podman logs "$reconciler" > "$dir/$phase-reconciler.log" 2>&1
    [[ $ready == yes ]]
    echo "PASS $phase API, Worker and Reconciler running on selected image"
}
stop_workers() {
    podman rm -f "$worker" >/dev/null
    podman rm -f "$reconciler" >/dev/null
}

start_api "$prior" "$source_db" prior-empty
probe seed > "$dir/fixture.json"
probe verify
echo 'PASS prior API created and read synthetic business records'
stop_api

podman exec "$pg" pg_dump -h 127.0.0.1 -U postgres -Fc "$source_db" > "$dir/synthetic.dump"
podman exec -i "$pg" pg_restore --list < "$dir/synthetic.dump" > "$dir/archive-toc.txt"
sha256sum "$dir/synthetic.dump" > "$dir/archive.sha256"
psql -d postgres -c "CREATE DATABASE $restore_db;" >/dev/null
podman exec -i "$pg" pg_restore -h 127.0.0.1 -U postgres --exit-on-error -d "$restore_db" < "$dir/synthetic.dump"
echo 'PASS backup restored into independent database'

start_api "$candidate" "$restore_db" candidate-upgrade
start_workers "$candidate" "$restore_db" candidate-upgrade
probe verify
echo 'PASS candidate reads restored agent, service and pinned session'
psql -d postgres -Atc "SELECT json_build_object(
    'max_connections', current_setting('max_connections')::int,
    'restore_database_connections', count(*) FILTER (WHERE datname='$restore_db'))
    FROM pg_stat_activity;" > "$dir/capacity-snapshot.json"
podman run -d --name "$receiver" --network "container:$pg" -v "$dir:/rehearsal" \
    "$candidate" python /rehearsal/receiver.py >/dev/null
psql -d postgres -c "ALTER DATABASE $restore_db ALLOW_CONNECTIONS false;
    SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname='$restore_db';" >/dev/null
probe fault
podman exec "$api" python /rehearsal/notify.py 503
printf '{"signal":"api_readiness","state":"firing","http":503,"at":"%s"}\n' \
    "$(date -u +%FT%TZ)" > "$dir/readiness-events.jsonl"
echo 'PASS readiness changes to 503 while liveness remains 200'
psql -d postgres -c "ALTER DATABASE $restore_db ALLOW_CONNECTIONS true;" >/dev/null
for _ in $(seq 15); do
    if probe verify 2>/dev/null; then break; fi
    sleep 1
done
probe verify
podman exec "$api" python /rehearsal/notify.py 200
printf '{"signal":"api_readiness","state":"resolved","http":200,"at":"%s"}\n' \
    "$(date -u +%FT%TZ)" >> "$dir/readiness-events.jsonl"
echo 'PASS readiness and business reads recover after database reconnect'
python3 - "$dir/received-alerts.jsonl" <<'PY'
import json
import sys
with open(sys.argv[1]) as source:
    received = [json.loads(line) for line in source]
assert [(row["state"], row["http"]) for row in received] == [("firing", 503), ("resolved", 200)]
PY
echo 'PASS independent HTTP receiver accepted and recorded alert and recovery'
stop_workers
stop_api

start_api "$prior" "$restore_db" prior-rollback
start_workers "$prior" "$restore_db" prior-rollback
probe verify
echo 'PASS prior image reads the migrated database after rollback'
stop_workers
stop_api

psql -d postgres -c 'CREATE DATABASE v71_candidate_empty_test;' >/dev/null
start_api "$candidate" v71_candidate_empty_test candidate-empty
probe seed > "$dir/candidate-empty-fixture.json"
echo 'PASS candidate initializes empty database and accepts writes'
