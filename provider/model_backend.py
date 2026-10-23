"""DeepSeek Anthropic-format connection; credentials never enter guest context."""
import json,os,signal,subprocess,tempfile,time
from pathlib import Path


def validate(request):
    messages,tools=request['messages'],request['tools']
    if 'system' in request and (not isinstance(request['system'],str) or len(request['system'].encode())>1024):raise ValueError('Invalid system message')
    if not isinstance(messages,list) or not 1<=len(messages)<=8 or not isinstance(tools,list) or len(tools)>2:raise ValueError('Invalid model input')
    for item in messages:
        if not isinstance(item,dict) or set(item)!={'role','content'} or item['role'] not in ('user','assistant') or not isinstance(item['content'],(str,list)):raise ValueError('Invalid message')
    for tool in tools:
        if not isinstance(tool,dict) or set(tool)!={'name','description','input_schema'} or tool['name'] not in ('runtime_info','summarize_csv'):raise ValueError('Model tool catalog restricted')
        schema = ({'type':'object','properties':{'kind':{'type':'string','enum':['vm','microvm','container']}},'required':['kind'],'additionalProperties':False}
                  if tool['name']=='runtime_info' else {'type':'object','properties':{},'additionalProperties':False})
        if tool['input_schema']!=schema:raise ValueError('Model tool schema mismatch')
        if not isinstance(tool['description'],str) or len(tool['description'])>200:raise ValueError('Invalid description')


def encode(request):
    data=json.dumps(request,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()
    if len(data)>4096:raise ValueError('Model request exceeds limit')
    return data


def invoke(request,check=lambda:None):
    with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
        child=subprocess.Popen([os.sys.executable,'-I','-B',str(Path(__file__).with_name('model_bridge.py'))],stdin=subprocess.PIPE,stdout=out,stderr=err,env={'PATH':'/usr/bin:/bin'},start_new_session=True)
        try:
            child.stdin.write(encode(request));child.stdin.close();deadline=time.monotonic()+35
            while child.poll() is None:
                check()
                if time.monotonic()>=deadline:raise TimeoutError('Model deadline exceeded')
                time.sleep(.05)
            if child.returncode:raise RuntimeError('Model request failed')
            out.seek(0);raw=out.read(4097)
            if len(raw)>4096:raise ValueError('Model response exceeds limit')
            return json.loads(raw)
        finally:
            try:os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            child.wait()
