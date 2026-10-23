"""Bounded subprocess lifecycle for trusted MCP client/server code."""
import json,os,signal,subprocess,tempfile,time
from pathlib import Path


def invoke(request,check=lambda:None):
    env={'PATH':'/usr/bin:/bin','OTEL_SDK_DISABLED':'true','PYTHONDONTWRITEBYTECODE':'1'}
    with tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err:
        child=subprocess.Popen(['/opt/mcp-venv/bin/python','-I','-B',str(Path(__file__).with_name('mcp_bridge.py'))],stdin=subprocess.PIPE,stdout=out,stderr=err,env=env,start_new_session=True)
        try:
            child.stdin.write(json.dumps(request,separators=(',',':')).encode());child.stdin.close()
            deadline=time.monotonic()+5
            while child.poll() is None:
                check()
                if time.monotonic()>=deadline:raise TimeoutError('MCP deadline exceeded')
                time.sleep(.05)
            if child.returncode:raise RuntimeError('MCP helper failed')
            out.seek(0);raw=out.read(12001)
            if len(raw)>12000:raise ValueError('MCP response exceeds limit')
            return json.loads(raw)
        finally:
            # Also clean descendants if the fixed helper exits before its server.
            try:os.killpg(child.pid,signal.SIGTERM)
            except ProcessLookupError:pass
            try:child.wait(timeout=.3)
            except subprocess.TimeoutExpired:
                try:os.killpg(child.pid,signal.SIGKILL)
                except ProcessLookupError:pass
                child.wait()
            # Worker is container PID 1; reap an adopted stdio child after interruption.
            until=time.monotonic()+.3
            while time.monotonic()<until:
                try:
                    pid,_=os.waitpid(-1,os.WNOHANG)
                    if pid==0:time.sleep(.02)
                except ChildProcessError:break
