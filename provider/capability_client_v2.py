"""Guest-only v2 SDK. Serial mailbox, no network/identity/configuration credentials."""
import json
import pathlib
import threading
import time

_root=pathlib.Path('/workspace')
_seq=0
_unresolved=False
_lock=threading.Lock()


def call(op,key=None,value=None,*,messages=None,tools=None,system=None,expected_revision=None):
    global _seq,_unresolved
    with _lock:
        if _unresolved:raise RuntimeError('Previous capability result unresolved; stop this turn')
        seq=_seq+1
        request={'seq':seq,'op':op}
        if op in ('mcp.call','mcp_remote.call','mcp_business.call'):request.update(tool=key,arguments=value)
        elif op in ('long_memory.get','long_memory.put','long_memory.delete'):
            request['key']=key
            if op!='long_memory.get':request['expected_revision']=expected_revision
            if op=='long_memory.put':request['value']=value
        elif op=='knowledge.search':request['query']=key
        elif op=='code.execute':request['source']=key
        elif op=='browser.navigate':request['target']=key
        elif op in ('browser.acquire','browser.extract','code.acquire'):pass
        elif op=='model.call':
            request.update(messages=messages,tools=tools or [])
            if system is not None:request['system']=system
        elif op not in ('mcp.list','mcp_remote.list','mcp_business.list'):
            request['key']=key
            if op=='put':request['value']=value
        raw=json.dumps(request,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()
        limit=65536 if op in ('model.call','code.execute') else 4096
        if len(raw)>limit or seq>24:raise ValueError('V2 capability request limit exceeded')
        temporary=_root/'capability-request.tmp'
        with temporary.open('xb') as stream:stream.write(raw)
        temporary.replace(_root/'capability-request.json');_seq=seq
        deadline=time.monotonic()+(45 if op in ('model.call','browser.acquire','code.acquire','code.execute','mcp_remote.list','mcp_remote.call','mcp_business.list','mcp_business.call') else 20 if op.startswith('browser.') else 8)
        while time.monotonic()<deadline:
            try:
                with (_root/'capability-response.json').open('rb') as stream:data=stream.read(16385)
                if len(data)>16384:raise ValueError('V2 capability response too large')
                response=json.loads(data)
                if type(response) is not dict:raise ValueError('Invalid capability response')
                if response.get('seq')==seq:
                    if response.get('error') in {'RESULT_UNKNOWN','DOWNSTREAM_TIMEOUT','DOWNSTREAM_FAILED','INTERRUPTED'}:_unresolved=True
                    return response
            except FileNotFoundError:pass
            time.sleep(.05)
        _unresolved=True
        raise TimeoutError('Capability result unresolved; request was not reissued')
