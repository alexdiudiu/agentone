"""Copied into the guest as analyze.py; never imports Agent source on the host."""
import json
import pathlib
import subprocess
import sys

root = pathlib.Path('/workspace')
context = (root / 'agent-input.json').read_bytes()
metadata = json.loads(context)
command = [sys.executable, '-I', '-B', '/workspace/agent.py']
if metadata.get('dependencies'):
    # -I isolates ambient paths; only the verified fixed vendor directory is added.
    bootstrap = "import sys,runpy;sys.path.insert(0,'/workspace/vendor');runpy.run_path('/workspace/agent.py',run_name='__main__')"
    command = [sys.executable, '-I', '-B', '-c', bootstrap]
with (root / 'agent.stdout').open('wb') as out, (root / 'agent.stderr').open('wb') as err:
    child = subprocess.run(command, input=context,
                           stdout=out, stderr=err, cwd='/workspace/data')
with (root / 'agent.stderr').open('rb') as err:
    print(err.read(32000).decode(errors='replace'))
if child.returncode:
    raise SystemExit(child.returncode if 0 < child.returncode < 126 else 1)
with (root / 'agent.stdout').open('rb') as out:
    raw = out.read(20001)
if len(raw) > 20000:
    raise ValueError('Agent stdout exceeds 20000 bytes')
result = json.loads(raw)
if not isinstance(result, dict) or set(result) - {'protocol', 'result', 'workspace_commit'}:
    raise ValueError('Invalid result fields')
if result.get('protocol') != 'agentone-python-v1' or not isinstance(result.get('result'), dict):
    raise ValueError('Invalid result contract')
text = json.dumps(result, allow_nan=False, separators=(',', ':'))
if len(text.encode()) > 20000:
    raise ValueError('Agent result exceeds limit')
(root / 'agent-result.json').write_text(text)
print('AGENT_CONTRACT_COMPLETED')
