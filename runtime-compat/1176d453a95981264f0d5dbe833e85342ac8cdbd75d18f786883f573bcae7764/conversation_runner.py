"""Guest-only v2 launcher; copied to /workspace/analyze.py by the Worker."""
import pathlib
import hashlib
import runpy
import subprocess
import sys

root = pathlib.Path('/workspace')
contract = runpy.run_path(str(root / 'conversation_protocol.py'))
with (root / 'agent-input.json').open('rb') as stream:
    raw = stream.read(contract['CONTEXT_BYTES'] + 1)
metadata = contract['validate_context'](contract['decode'](raw, contract['CONTEXT_BYTES']))
with (root / 'agent.py').open('rb') as stream:
    source = stream.read(30001)
if len(source) > 30000 or 'sha256:' + hashlib.sha256(source).hexdigest() != metadata['snapshot']['agent_version']:
    raise ValueError('Agent source integrity failure')
command = [sys.executable, '-I', '-B', '/workspace/agent.py']
if metadata.get('dependencies'):
    bootstrap = "import sys,runpy;sys.path.insert(0,'/workspace/vendor');runpy.run_path('/workspace/agent.py',run_name='__main__')"
    command = [sys.executable, '-I', '-B', '-c', bootstrap]
with (root / 'agent.stdout').open('wb') as out, (root / 'agent.stderr').open('wb') as err:
    child = subprocess.run(command, input=contract['encode'](metadata, contract['CONTEXT_BYTES']),
                           stdout=out, stderr=err, cwd='/workspace/data')
with (root / 'agent.stderr').open('rb') as err:
    print(err.read(32000).decode(errors='replace'))
if child.returncode:
    raise SystemExit(child.returncode if 0 < child.returncode < 126 else 1)
with (root / 'agent.stdout').open('rb') as out:
    raw = out.read(contract['OUTPUT_BYTES'] + 1)
result = contract['validate_output'](contract['decode'](raw, contract['OUTPUT_BYTES']))
(root / 'agent-result.json').write_bytes(contract['encode'](result, contract['OUTPUT_BYTES']))
print('CONVERSATION_CONTRACT_COMPLETED')
