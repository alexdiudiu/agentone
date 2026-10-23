"""Independent contract fixture, not an external framework or model-backed Agent."""
import json
import os
import pathlib
import sys
import time

context = json.load(sys.stdin)
root = pathlib.Path(context['workspace']['path'])
args = context['input']
mode = args.get('mode', 'count')
if mode == 'delay':
    (root / 'state.json').write_text(json.dumps({'count':999}))
    time.sleep(90)
if mode == 'exit':
    raise SystemExit(7)
if mode == 'invalid':
    print('not-json')
    raise SystemExit(0)
if mode == 'symlink':
    os.symlink('/etc/passwd', root / 'stolen')
    print(json.dumps({'protocol':'agentone-python-v1','result':{},'workspace_commit':{'files':['stolen']}}))
    raise SystemExit(0)
if mode == 'escape':
    print(json.dumps({'protocol':'agentone-python-v1','result':{},'workspace_commit':{'files':['../agent.py']}}))
    raise SystemExit(0)
state = root / 'state.json'
prior = json.loads(state.read_text()) if state.exists() else {'count':0}
count = prior['count'] + 1
state.write_text(json.dumps({'count':count}))
print(json.dumps({'protocol':'agentone-python-v1',
                  'result':{'count':count,'previous':prior['count'],'base_revision':context['workspace']['revision']},
                  'workspace_commit':{'files':['state.json']}}))
