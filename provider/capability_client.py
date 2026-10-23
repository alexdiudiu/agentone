"""Guest-only SDK; no identity token, network access or host imports."""
import json
import os
import pathlib
import time

_seq = 0
_root = pathlib.Path('/workspace')


def call(op, key=None, value=None, *, messages=None, tools=None, system=None):
    global _seq
    _seq += 1
    request = {'seq':_seq,'op':op}
    if op=='mcp.call':request.update(tool=key,arguments=value)
    elif op=='model.call':
        request.update(messages=messages,tools=tools or [])
        if system is not None:request['system']=system
    elif op!='mcp.list':
        request['key']=key
        if op=='put':request['value']=value
    raw = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    if len(raw) > 4096 or _seq > 16:
        raise ValueError('Capability request limit exceeded')
    # This SDK runs only inside the caller's sandbox; host treats requests as hostile.
    temporary = _root / 'capability-request.tmp'
    with temporary.open('xb') as stream:
        stream.write(raw)
    temporary.replace(_root / 'capability-request.json')
    deadline = time.monotonic() + (45 if op=='model.call' else 8)
    while time.monotonic() < deadline:
        try:
            with (_root / 'capability-response.json').open('rb') as stream:
                data = stream.read(4097)
            if len(data) > 4096:
                raise ValueError('Capability response too large')
            response = json.loads(data)
            if response.get('seq') == _seq:
                return response
        except FileNotFoundError:
            pass
        time.sleep(.05)
    raise TimeoutError('Capability response timed out')
