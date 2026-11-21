#!/bin/bash
# Build the current platform image on a node and import it into containerd.
# Run from the repository root copy on the node: /root/agentone-build
set -euo pipefail
usage() {
  echo "usage: $0 <image:unique-tag>" >&2
  echo "example: $0 agentone/phase1:batch-b-v1" >&2
}
if [ "${1:-}" = "--help" ] || [ "${1:-}" = "-h" ]; then
  usage
  exit 0
fi
if [ "$#" -ne 1 ]; then
  usage
  exit 2
fi
tag="$1"
if [[ ! "$tag" =~ ^[a-zA-Z0-9][a-zA-Z0-9._:/-]*:[a-zA-Z0-9_][a-zA-Z0-9_.-]*$ ]] \
   || [ "${tag##*:}" = "latest" ]; then
  echo "an explicit, non-latest image tag is required" >&2
  exit 2
fi
here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "${here}/../.." && pwd)"

podman build -t "${tag}" -f "${here}/Containerfile" "${root}"
tar="/root/$(echo "${tag}" | tr '/:' '__').tar"
podman save -o "${tar}" "${tag}"
ctr -n k8s.io images import "${tar}"
ctr -n k8s.io images ls | grep "${tag}" || true
echo "built and imported ${tag} on $(hostname); tar at ${tar}"
