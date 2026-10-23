"""Agent One stdlib example: JSON stdin -> JSON stdout, explicit Workspace commit."""
import json
import pathlib
import sys

context = json.load(sys.stdin)
workspace = pathlib.Path(context['workspace']['path'])
state_file = workspace / 'counter.json'
previous = json.loads(state_file.read_text()) if state_file.exists() else {'runs': 0}
runs = previous['runs'] + 1
state_file.write_text(json.dumps({'runs': runs}))
print(json.dumps({
    'protocol': 'agentone-python-v1',
    'result': {'message': context['input'].get('message', 'Hello from my Agent'),
               'previous_runs': previous['runs'], 'runs': runs},
    'workspace_commit': {'files': ['counter.json']},
}))
