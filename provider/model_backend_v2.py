"""V2 subprocess boundary; large stdin is a regular file, no blocking pipe write."""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
from .model_protocol_v2 import validate, encode, decode, REQUEST_BYTES


def invoke(request, check=lambda:None):
    validate(request)
    with tempfile.TemporaryFile() as incoming, tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        incoming.write(encode(request,REQUEST_BYTES));incoming.seek(0)
        child=subprocess.Popen([os.sys.executable,'-I','-B',str(Path(__file__).with_name('model_bridge_v2.py'))],
            stdin=incoming,stdout=out,stderr=err,env={'PATH':'/usr/bin:/bin'},start_new_session=True)
        try:
            deadline=time.monotonic()+35
            while child.poll() is None:
                check()
                if time.monotonic()>=deadline:raise TimeoutError('Model deadline exceeded')
                time.sleep(.05)
            check()
            if child.returncode:raise RuntimeError('Model request failed')
            out.seek(0)
            return decode(out.read(15001),15000)
        finally:
            try:os.killpg(child.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            child.wait()
