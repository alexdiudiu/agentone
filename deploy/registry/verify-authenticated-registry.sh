#!/usr/bin/env bash
# Run on an authorized build node. The registry and its trust roots are temporary.
set -euo pipefail
umask 077

if [[ $# != 2 ]]; then
    echo 'usage: verify-authenticated-registry.sh <registry:tag> <cached-busybox:tag>' >&2
    exit 2
fi
registry_image=$1
test_image=$2
podman image exists "$test_image"
temp_dir=$(mktemp -d)
registry_id=
target=
pinned=
next_pinned=
next_image=
cleanup() {
    if [[ -n "$registry_id" ]]; then podman rm -f -v "$registry_id" >/dev/null; fi
    if [[ -n "$target" ]]; then podman untag "$target" "$target" >/dev/null 2>&1 || true; fi
    if [[ -n "$pinned" ]]; then podman untag "$pinned" "$pinned" >/dev/null 2>&1 || true; fi
    if [[ -n "$next_pinned" ]]; then podman untag "$next_pinned" "$next_pinned" >/dev/null 2>&1 || true; fi
    if [[ -n "$next_image" ]]; then podman rmi "$next_image" >/dev/null 2>&1 || true; fi
    rm -rf -- "$temp_dir"
}
trap cleanup EXIT
mkdir "$temp_dir/cert" "$temp_dir/registry"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=127.0.0.1' \
    -addext 'subjectAltName=IP:127.0.0.1' \
    -keyout "$temp_dir/registry/tls.key" -out "$temp_dir/cert/ca.crt" >/dev/null 2>&1
cp "$temp_dir/cert/ca.crt" "$temp_dir/registry/tls.crt"
openssl rand -hex 24 > "$temp_dir/password"
htpasswd -i -n -B smoke < "$temp_dir/password" > "$temp_dir/registry/htpasswd"
registry_id=$(podman run -d -p 127.0.0.1::5000 \
    -v "$temp_dir/registry:/run/preview-registry:ro,Z" \
    -e REGISTRY_HTTP_TLS_CERTIFICATE=/run/preview-registry/tls.crt \
    -e REGISTRY_HTTP_TLS_KEY=/run/preview-registry/tls.key \
    -e REGISTRY_AUTH=htpasswd \
    -e REGISTRY_AUTH_HTPASSWD_REALM=AgentOne-Preview \
    -e REGISTRY_AUTH_HTPASSWD_PATH=/run/preview-registry/htpasswd \
    "$registry_image")
endpoint=$(podman port "$registry_id" 5000/tcp)
for attempt in $(seq 1 30); do
    status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 \
        --cacert "$temp_dir/cert/ca.crt" "https://$endpoint/v2/" || true)
    [[ "$status" == 401 ]] && break
    sleep 1
done
[[ "$status" == 401 ]]
echo 'Unauthenticated HTTPS request rejected'
podman login --authfile "$temp_dir/auth.json" --cert-dir "$temp_dir/cert" \
    --username smoke --password-stdin "$endpoint" < "$temp_dir/password" >/dev/null
target="$endpoint/agentone-smoke/busybox:fixture"
podman tag "$test_image" "$target"
podman push --authfile "$temp_dir/auth.json" --cert-dir "$temp_dir/cert" \
    --digestfile "$temp_dir/digest" "$target"
digest=$(cat "$temp_dir/digest")
[[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
pinned="$endpoint/agentone-smoke/busybox@$digest"
podman pull --authfile "$temp_dir/auth.json" --cert-dir "$temp_dir/cert" "$pinned"
[[ "$(podman run --rm --network none --pull=never "$pinned" /bin/echo agentone-registry-smoke)" == agentone-registry-smoke ]]
echo "Authenticated push, digest pull, and isolated execution verified at $digest"

# Publish a second digest under the same fixture tag.
next_image="localhost/agentone-registry-smoke:revision-${temp_dir##*.}"
mkdir "$temp_dir/build"
printf 'FROM %s\nLABEL org.agentone.fixture.revision="2"\n' "$test_image" > "$temp_dir/build/Containerfile"
podman build --pull=false --network none -t "$next_image" "$temp_dir/build"
podman push --authfile "$temp_dir/auth.json" --cert-dir "$temp_dir/cert" \
    --digestfile "$temp_dir/next-digest" "$next_image" "docker://$target"
next_digest=$(cat "$temp_dir/next-digest")
[[ "$next_digest" =~ ^sha256:[0-9a-f]{64}$ && "$next_digest" != "$digest" ]]
next_pinned="$endpoint/agentone-smoke/busybox@$next_digest"
podman pull --authfile "$temp_dir/auth.json" --cert-dir "$temp_dir/cert" "$next_pinned"

# Reload credentials on the same private registry and keep both manifests.
openssl rand -hex 24 > "$temp_dir/new-password"
htpasswd -i -n -B smoke < "$temp_dir/new-password" > "$temp_dir/registry/htpasswd"
podman restart "$registry_id" >/dev/null
[[ "$(podman port "$registry_id" 5000/tcp)" == "$endpoint" ]]
for attempt in $(seq 1 30); do
    status=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 \
        --cacert "$temp_dir/cert/ca.crt" "https://$endpoint/v2/" || true)
    [[ "$status" == 401 ]] && break
    sleep 1
done
[[ "$status" == 401 ]]
if podman login --authfile "$temp_dir/old-auth.json" --cert-dir "$temp_dir/cert" \
    --username smoke --password-stdin "$endpoint" < "$temp_dir/password" >/dev/null 2>&1; then
    echo 'Old registry credential remained valid' >&2
    exit 1
fi
podman login --authfile "$temp_dir/new-auth.json" --cert-dir "$temp_dir/cert" \
    --username smoke --password-stdin "$endpoint" < "$temp_dir/new-password" >/dev/null
podman pull --authfile "$temp_dir/new-auth.json" --cert-dir "$temp_dir/cert" "$pinned"
[[ "$(podman run --rm --network none --pull=never "$pinned" /bin/echo agentone-registry-smoke)" == agentone-registry-smoke ]]
echo "Old credential denied; rollback pulled and ran $digest after publishing $next_digest"
