#!/bin/bash
# Move host-local build materials to the shared CephFS, verifying before delete.
set -euo pipefail
ROOT=${ARTIFACTS_ROOT:-/data/agentone-artifacts}
LOG=${ARTIFACTS_LOG:-/var/log/agentone-artifacts-migrate.log}
MODE=${MODE:-move}          # move | copy
HOST=$(hostname)
exec 9>/var/lock/agentone-artifacts.lock
flock -n 9 || exit 0
if ! mountpoint -q "$ROOT"; then
  echo "$(date -Is) $HOST: artifacts filesystem is not mounted" >> "$LOG"
  exit 1
fi
mkdir -p "$ROOT/materials/build-artifacts/$HOST" "$ROOT/materials/models" \
         "$ROOT/materials/cuda" "$ROOT/materials/ollama"

move_path() {
  local src=$1 dest=$2 base
  [ -e "$src" ] || return 0
  mkdir -p "$dest"
  rsync -a --checksum "$src" "$dest"/
  base=$(basename "$src")
  if [ "$MODE" = move ]; then
    if [ -d "$src" ]; then
      diff -rq "$src" "$dest/$base" >/dev/null || { echo "$(date -Is) verify failed $src" >> "$LOG"; return 1; }
      rm -rf -- "$src"
    else
      cmp -s "$src" "$dest/$base" || { echo "$(date -Is) verify failed $src" >> "$LOG"; return 1; }
      rm -f -- "$src"
    fi
  fi
  echo "$(date -Is) $MODE $src -> $dest" >> "$LOG"
}

for f in /root/agentone_phase1_batch-a-v*.tar /root/browser-tool-wp3-v*.tar; do
  [ -e "$f" ] && move_path "$f" "$ROOT/materials/build-artifacts/$HOST"
done
for d in /root/agentone-v4*.????; do
  [ -d "$d" ] && move_path "$d" "$ROOT/materials/build-artifacts/$HOST"
done
if [ -f /etc/agentone-artifacts.list ]; then
  while IFS='|' read -r src dest; do
    [ -z "${src:-}" ] && continue
    case "$src" in \#*) continue ;; esac
    dest=${dest:-materials/misc/$HOST}
    dest=${dest//\{host\}/$HOST}
    move_path "$src" "$ROOT/$dest"
  done < /etc/agentone-artifacts.list
fi
echo "$(date -Is) $HOST: migration pass complete (mode=$MODE)" >> "$LOG"
