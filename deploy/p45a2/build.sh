#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
# OUTPUT must be a new operator-owned build directory; old files must not leak in.
output=${1:?Pass a new absolute output directory}
case "$output" in /*) ;; *) echo 'Absolute output directory required' >&2;exit 1;; esac
if test -e "$output"; then echo 'Build output already exists' >&2;exit 1;fi
mkdir -p "$output/wheels"
build_image=agentone-provider-lab:51dd3fc789f6d09e
scripts="$(pwd)/deploy/p45a2"
cp "$scripts/requirements.lock" "$output/requirements.lock"
docker run --rm --network host --cap-drop ALL --security-opt no-new-privileges:true -v "$output:/out" "$build_image" python -m pip download --index-url https://pypi.tuna.tsinghua.edu.cn/simple --require-hashes --only-binary=:all: --platform manylinux2014_x86_64 --python-version 312 --implementation cp --abi cp312 --dest /out/wheels -r /out/requirements.lock
docker run --rm --network host --cap-drop ALL --security-opt no-new-privileges:true -v "$output:/out" -v "$scripts:/scripts:ro" "$build_image" python /scripts/build_bundle.py
cmp "$scripts/requirements.lock" "$output/requirements.lock"
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true -v "$output:/out" "$build_image" python -m pip install --no-compile --ignore-installed --no-index --require-hashes --find-links /out/wheels --target /out/vendor -r /out/requirements.lock
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges:true -v "$output:/out" -v "$scripts:/scripts:ro" "$build_image" python /scripts/package_bundle.py
python3 - "$output/bundle-manifest.json" <<'PY'
import json,sys
from provider.dependencies import profile
actual=json.load(open(sys.argv[1]));assert actual['sha256']==profile('langgraph-v1')['sha256'],'Rebuild checksum differs; do not replace deployed bundle'
print('LOCKED_REBUILD_PASS',actual['sha256'])
PY
