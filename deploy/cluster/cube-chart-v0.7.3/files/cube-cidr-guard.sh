#!/bin/bash
# Corrected sandbox-CIDR conflict check for CubeSandbox 0.7.3 (local fork).
#
# Why this exists:
#   Upstream cube-node-init (v0.7.3) check_cidr_conflict scans *all* host
#   addresses and routes and fails on any overlap with cubeNode.network.cidr.
#   After the first successful install the node always carries Cube's own
#   cube-dev address (e.g. 10.240.0.1/16) and the kernel route
#   "10.240.0.0/16 dev cube-dev", so every later node-bootstrap run (chart
#   upgrade, pod restart) reports a false conflict.
#
# What this guard does instead:
#   * overlaps with Cube-owned interfaces (cube-dev, cubevs, cube-*) are self
#     and are ignored;
#   * overlaps with any other host address or route (management network,
#     storage network, tunnels, other bridges) still FAIL;
#   * CIDR syntax/alignment is validated the same way as upstream.
#
# Upstream CHECK_CIDR must stay disabled (values.yaml
# bootstrap.nodeInit.checkCIDR=false) so exactly one check runs.
#
# Test hook: CUBE_CIDR_GUARD_IP_CMD replaces the ip/nsenter invocation, and
# CUBE_NODE_HOST_NETWORK=false avoids nsenter. See scripts/test-cube-cidr-guard.sh.
set -euo pipefail

CIDR="${CUBE_SANDBOX_NETWORK_CIDR:-}"

log() { printf 'cube-cidr-guard: %s\n' "$*"; }
fail() {
  printf 'cube-cidr-guard: ERROR: %s\n' "$*" >&2
  exit 1
}

[ -n "$CIDR" ] || { log "CUBE_SANDBOX_NETWORK_CIDR is empty; nothing to check"; exit 0; }

ip_to_int() {
  local ip="$1" a b c d
  IFS=. read -r a b c d <<< "$ip"
  [ -n "$a" ] && [ -n "$b" ] && [ -n "$c" ] && [ -n "$d" ] || return 1
  case "${a}${b}${c}${d}" in
    ''|*[!0-9]*) return 1 ;;
  esac
  [ "$a" -le 255 ] && [ "$b" -le 255 ] && [ "$c" -le 255 ] && [ "$d" -le 255 ] || return 1
  echo $((a * 16777216 + b * 65536 + c * 256 + d))
}

int_to_ip() {
  local n="$1"
  echo "$((n >> 24 & 255)).$((n >> 16 & 255)).$((n >> 8 & 255)).$((n & 255))"
}

cidr_range() {
  local cidr="$1" ip="${1%/*}" mask="${1#*/}" ip_int host_bits block_size start
  [ "$ip" != "$cidr" ] || return 1
  case "$mask" in
    ''|*[!0-9]*) return 1 ;;
  esac
  [ "$mask" -ge 0 ] && [ "$mask" -le 32 ] || return 1
  ip_int="$(ip_to_int "$ip")" || return 1
  host_bits=$((32 - mask))
  if [ "$host_bits" -eq 32 ]; then
    block_size=4294967296
  else
    block_size=$((1 << host_bits))
  fi
  start=$((ip_int / block_size * block_size))
  printf '%s %s\n' "$start" "$((start + block_size - 1))"
}

cidr_overlaps() {
  local a_range b_range
  a_range="$(cidr_range "$1")" || return 1
  b_range="$(cidr_range "$2")" || return 1
  # shellcheck disable=SC2086
  set -- $a_range $b_range
  [ "$1" -le "$4" ] && [ "$3" -le "$2" ]
}

validate_cidr() {
  local cidr="$1" ip="${1%/*}" mask="${1#*/}" ip_int host_bits block_size aligned
  [ "$ip" != "$cidr" ] || fail "CUBE_SANDBOX_NETWORK_CIDR must be IPv4 CIDR, got ${cidr}"
  case "$mask" in
    ''|*[!0-9]*) fail "invalid CIDR mask: ${cidr}" ;;
  esac
  [ "$mask" -ge 8 ] && [ "$mask" -le 30 ] || fail "CIDR mask must be between 8 and 30: ${cidr}"
  ip_int="$(ip_to_int "$ip")" || fail "invalid CIDR IP: ${cidr}"
  host_bits=$((32 - mask))
  block_size=$((1 << host_bits))
  aligned=$((ip_int / block_size * block_size))
  [ "$ip_int" -eq "$aligned" ] ||
    fail "CIDR is not aligned to network address: ${cidr}; did you mean $(int_to_ip "$aligned")/${mask}"
}

normalize_existing_cidr() {
  local token="$1" ip mask
  case "$token" in
    default|broadcast|throw|unreachable|blackhole|prohibit|local|nat|multicast|'') return 1 ;;
  esac
  case "$token" in
    */*) ip="${token%/*}"; mask="${token#*/}" ;;
    *) ip="$token"; mask=32 ;;
  esac
  case "$mask" in
    ''|*[!0-9]*) return 1 ;;
  esac
  [ "$mask" -ge 0 ] && [ "$mask" -le 32 ] || return 1
  ip_to_int "$ip" >/dev/null 2>&1 || return 1
  printf '%s/%s\n' "$ip" "$mask"
}

# Cube owns these interfaces; their addresses/routes are the sandbox network
# itself, not a conflict with it.
is_cube_iface() {
  case "$1" in
    cube-dev|cube-dev.*|cubevs|cubevs*|cube-*|cube_*) return 0 ;;
  esac
  return 1
}

# True only when `inner` lies fully inside `outer`.
cidr_contains() {
  local outer_range inner_range
  outer_range="$(cidr_range "$1")" || return 1
  inner_range="$(cidr_range "$2")" || return 1
  # shellcheck disable=SC2086
  set -- $outer_range $inner_range
  [ "$1" -le "$3" ] && [ "$4" -le "$2" ]
}

# An entry is "self" only if BOTH hold:
#   * it belongs to a Cube-owned interface (name check alone is too broad), and
#   * its address/route is inside the configured sandbox CIDR.
# A Cube-named interface carrying a foreign or wider range is a real conflict.
is_self_cube_entry() {
  local iface="$1" existing="$2"
  [ -n "$iface" ] || return 1
  is_cube_iface "$iface" || return 1
  cidr_contains "$CIDR" "$existing"
}

cidr_ip() {
  if [ -n "${CUBE_CIDR_GUARD_IP_CMD:-}" ]; then
    "$CUBE_CIDR_GUARD_IP_CMD" "$@"
    return
  fi
  if [ "${CUBE_NODE_HOST_NETWORK:-true}" = "true" ]; then
    # The bootstrap Pod is always on the Pod network; node-init inspects the
    # host netns through PID 1 (DaemonSet runs with hostPID).
    nsenter --target 1 --net -- ip "$@"
  else
    ip "$@"
  fi
}

route_dev() {
  # Print the interface a route line egresses through ("" if none).
  local prev="" word
  for word in $1; do
    if [ "$prev" = "dev" ]; then
      printf '%s\n' "$word"
      return
    fi
    prev="$word"
  done
}

main() {
  validate_cidr "$CIDR"

  # Reading the host netns must succeed. An empty listing is NOT "no conflict":
  # a failed nsenter/ip would otherwise silently disable the check.
  local addr_out route_out
  if [ -z "${CUBE_CIDR_GUARD_IP_CMD:-}" ]; then
    command -v ip >/dev/null 2>&1 || fail "ip command not found; refusing to report a clean result"
    if [ "${CUBE_NODE_HOST_NETWORK:-true}" = "true" ]; then
      command -v nsenter >/dev/null 2>&1 || fail "nsenter not found; cannot inspect the host netns"
    fi
  fi
  addr_out="$(cidr_ip -o -4 addr show)" ||
    fail "failed to read host addresses (ip/nsenter error); refusing to continue"
  route_out="$(cidr_ip -o -4 route show)" ||
    fail "failed to read host routes (ip/nsenter error); refusing to continue"
  [ -n "$addr_out" ] || fail "host address listing is empty; refusing to report a clean result"
  [ -n "$route_out" ] || fail "host route listing is empty; refusing to report a clean result"

  log "checking ${CIDR} against host addresses/routes (only Cube-owned entries inside ${CIDR} are ignored)"

  local conflicts="" candidate kind detail existing iface
  while read -r candidate kind detail; do
    [ -n "$candidate" ] || continue
    existing="$(normalize_existing_cidr "$candidate" || true)"
    [ -n "$existing" ] || continue

    if [ "$kind" = "addr" ]; then
      iface="$detail"
    else
      iface="$(route_dev "$detail")"
    fi

    is_self_cube_entry "$iface" "$existing" && continue

    if cidr_overlaps "$CIDR" "$existing"; then
      conflicts="${conflicts}
- ${kind} ${existing} ${detail}"
    fi
  done < <(
    {
      printf '%s\n' "$addr_out" | awk '{print $4 " addr " $2}'
      printf '%s\n' "$route_out" | awk '{print $1 " route " $0}'
    } | awk 'NF'
  )

  if [ -n "$conflicts" ]; then
    fail "CUBE_SANDBOX_NETWORK_CIDR ${CIDR} overlaps host network entries that are not Cube-owned:${conflicts}
Move cubeNode.network.cidr to a non-overlapping private range. Do not disable
this check; it protects management/storage/Pod/Service reachability."
  fi
  log "ok: ${CIDR} conflicts only with Cube-owned interfaces or nothing"
}

if [ "${CUBE_CIDR_GUARD_SOURCE_ONLY:-0}" != "1" ]; then
  main "$@"
fi
