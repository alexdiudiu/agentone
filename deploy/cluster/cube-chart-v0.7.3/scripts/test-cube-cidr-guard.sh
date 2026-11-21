#!/bin/bash
# Unit tests for files/cube-cidr-guard.sh (local corrected CIDR check).
# No cluster access needed; fixtures fake `ip addr/route` output.
set -uo pipefail

here="$(cd "$(dirname "$0")/.." && pwd)"
guard="${here}/files/cube-cidr-guard.sh"
tmp="$(mktemp -d)"
trap 'rm -rf "${tmp}"' EXIT

cat > "${tmp}/fake-ip" <<'EOS'
#!/bin/bash
case "${FAKE_MODE:-ok}" in
  fail) exit 1 ;;
  empty) exit 0 ;;
esac
case "$*" in
  *"addr show"*) cat "${ADDR_FIXTURE}" ;;
  *"route show"*) cat "${ROUTE_FIXTURE}" ;;
esac
EOS
chmod +x "${tmp}/fake-ip"

pass=0
failed=0

run_guard() {
  CUBE_CIDR_GUARD_IP_CMD="${tmp}/fake-ip" \
  CUBE_NODE_HOST_NETWORK=false \
  CUBE_SANDBOX_NETWORK_CIDR="${CIDR:-10.240.0.0/16}" \
  ADDR_FIXTURE="${tmp}/addr" \
  ROUTE_FIXTURE="${tmp}/route" \
  FAKE_MODE="${FAKE_MODE:-ok}" \
  "${guard}" >"${tmp}/out" 2>&1
}

expect() {
  local name="$1" want="$2" rc=0
  run_guard || rc=$?
  if { [ "$want" = "pass" ] && [ "$rc" -eq 0 ]; } || { [ "$want" = "fail" ] && [ "$rc" -ne 0 ]; }; then
    printf 'PASS %s\n' "$name"
    pass=$((pass + 1))
  else
    printf 'FAIL %s (want %s, rc=%s)\n' "$name" "$want" "$rc"
    sed 's/^/      /' "${tmp}/out" | head -6
    failed=$((failed + 1))
  fi
}

fixture() {
  printf '%s\n' "$1" > "${tmp}/addr"
  printf '%s\n' "$2" > "${tmp}/route"
}

# 1. The upgrade case: only Cube's own cube-dev address + route.
fixture '2: cube-dev    inet 10.240.0.1/16 brd 10.240.255.255 scope global cube-dev\       valid_lft forever preferred_lft forever' \
        '10.240.0.0/16 dev cube-dev proto kernel scope link src 10.240.0.1 '
expect "self cube-dev ignored on upgrade" pass

# 2. Real conflict: a management address inside the sandbox CIDR.
fixture '2: bond_mgmt    inet 10.240.5.1/24 brd 10.240.5.255 scope global bond_mgmt' \
        '10.240.5.0/24 dev bond_mgmt proto kernel scope link src 10.240.5.1'
expect "non-cube address overlap rejected" fail

# 3. Real conflict: storage VLAN address.
fixture '3: bond_mgmt.160    inet 10.240.1.1/24 brd 10.240.1.255 scope global bond_mgmt.160' \
        '10.240.1.0/24 dev bond_mgmt.160 proto kernel scope link src 10.240.1.1'
expect "storage VLAN overlap rejected" fail

# 4. Real conflict: a route into the sandbox CIDR via the management gateway.
fixture '2: bond_mgmt    inet 172.16.3.11/24 brd 172.16.3.255 scope global bond_mgmt' \
        '10.240.0.0/16 via 172.16.3.254 dev bond_mgmt proto static'
expect "non-cube route overlap rejected" fail

# 5. No overlap at all.
fixture '2: bond_mgmt    inet 172.16.3.11/24 brd 172.16.3.255 scope global bond_mgmt' \
        '172.16.3.0/24 dev bond_mgmt proto kernel scope link src 172.16.3.11'
expect "clean host passes" pass

# 6. Self plus normal management network, the real node layout.
fixture '2: bond_mgmt    inet 172.16.3.11/24 brd 172.16.3.255 scope global bond_mgmt
3: cube-dev    inet 10.240.0.1/16 brd 10.240.255.255 scope global cube-dev' \
        '172.16.3.0/24 dev bond_mgmt proto kernel scope link src 172.16.3.11
10.240.0.0/16 dev cube-dev proto kernel scope link src 10.240.0.1 '
expect "self cube-dev plus mgmt network passes" pass

# 7. Cube-owned bridge route is self too.
fixture '2: cube-egress0    inet 10.240.9.1/24 brd 10.240.9.255 scope global cube-egress0' \
        '10.240.9.0/24 dev cube-egress0 proto kernel scope link src 10.240.9.1'
expect "cube-* interface ignored" pass

# 8. Invalid CIDR is still rejected.
fixture '2: bond_mgmt    inet 172.16.3.11/24 brd 172.16.3.255 scope global bond_mgmt' \
        '172.16.3.0/24 dev bond_mgmt proto kernel scope link src 172.16.3.11'
CIDR=10.240.1.0/16 expect "unaligned CIDR rejected" fail
unset CIDR

# 9. A Cube-named interface carrying a range WIDER than the sandbox CIDR is a
#    real conflict: the name alone must not whitelist it.
fixture '2: cube-dev    inet 10.240.0.1/15 brd 10.241.255.255 scope global cube-dev' \
        '10.240.0.0/15 dev cube-dev proto kernel scope link src 10.240.0.1'
expect "cube-named interface with wider range rejected" fail

# 10. ip/nsenter failure must fail closed, not report "no conflict".
fixture '2: bond_mgmt    inet 172.16.3.11/24 brd 172.16.3.255 scope global bond_mgmt' \
        '172.16.3.0/24 dev bond_mgmt proto kernel scope link src 172.16.3.11'
FAKE_MODE=fail expect "ip read failure fails closed" fail
unset FAKE_MODE

# 11. Empty listing must fail closed.
FAKE_MODE=empty expect "empty listing fails closed" fail
unset FAKE_MODE

printf '\n%d passed, %d failed\n' "$pass" "$failed"
[ "$failed" -eq 0 ]
