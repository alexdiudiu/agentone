#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
test "$(id -u)" = 0
test -f provider/worker.py
revision=$(tar --sort=name --mtime='UTC 2026-01-01' --owner=0 --group=0 --numeric-owner --exclude='__pycache__' --exclude='.env*' -cf - provider vm_broker validation/p0/workload deploy/p1 deploy/p3 tests | sha256sum | cut -c1-16)
image="agentone-provider-lab:${revision}"
if ss -lnt | awk '{print $4}' | grep -qE ':18100$'; then
  if ! systemctl is-active --quiet agentone-provider-lab; then
    echo 'Port 18100 occupied by another service' >&2; exit 1
  fi
fi
python3 deploy/p1/bootstrap.py
systemctl restart agentone-vm-broker.service
python3 - <<'PYREADY'
import time
from provider.vm import VMAdapter
for attempt in range(30):
    try:
        VMAdapter().list_managed()
        break
    except (OSError, RuntimeError):
        if attempt == 29:
            raise
        time.sleep(1)
PYREADY
if ! docker image inspect "$image" > /dev/null 2>&1; then
  docker build -f provider/Dockerfile -t "$image" .
fi
docker run --rm --network none --entrypoint python "$image" -m compileall -q /app/provider
socket_gid=$(stat -c %g /var/run/docker.sock)
if test -f deploy/p1/.env; then cp deploy/p1/.env deploy/p1/.env.previous; fi
printf 'PROVIDER_IMAGE=%s\nPROVIDER_REVISION=%s\nDOCKER_GID=%s\n' "$image" "$revision" "$socket_gid" > deploy/p1/.env
python3 - <<'PYCONFIG'
from pathlib import Path
prior = Path('deploy/p1/.env.previous')
allowed = {'PROVIDER_CPU_BUDGET', 'PROVIDER_MEMORY_BUDGET_MB', 'PROVIDER_DISABLED_BACKENDS'}
if prior.exists():
    entries = dict(line.split('=', 1) for line in prior.read_text().splitlines() if '=' in line and line.split('=', 1)[0] in allowed)
    with Path('deploy/p1/.env').open('a') as out:
        for key, value in entries.items():
            out.write(key + '=' + value + '\n')
PYCONFIG
cat > /etc/systemd/system/agentone-provider-lab.service <<EOF
[Unit]
Description=Agent One Container Provider Lab
After=docker.service network-online.target agentone-vm-broker.service
Requires=docker.service agentone-vm-broker.service

[Service]
Type=simple
WorkingDirectory=$(pwd)/deploy/p1
ExecStart=/usr/bin/docker compose up --no-build --remove-orphans
ExecStop=/usr/bin/docker compose down
Restart=on-failure
RestartSec=3
TimeoutStopSec=40

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable agentone-provider-lab.service
systemctl restart agentone-provider-lab.service
echo "Deployed artifact: $revision"
