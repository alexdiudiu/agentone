"""Exact pinned guest runtime bundles; compatibility bytes never execute on the host."""
import hashlib,json,re
from pathlib import Path
from .db import Conflict

FILES=('conversation_runner.py','conversation_protocol.py','model_protocol_v2.py','capability_client_v2.py')
ROOT=Path(__file__).resolve().parent.parent/'runtime-compat'


def fingerprint(sources):return {name:hashlib.sha256(raw).hexdigest() for name,raw in sources.items()}

def current():return {name:Path(__file__).with_name(name).read_bytes() for name in FILES}

def bundle_id(hashes):return hashlib.sha256(json.dumps(hashes,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def select(hashes=None):
    live=current()
    if hashes is None or hashes==fingerprint(live):return live
    if type(hashes) is not dict or set(hashes)!=set(FILES) or any(type(h) is not str or not re.fullmatch('[a-f0-9]{64}',h) for h in hashes.values()):
        raise Conflict('Pinned Harness runtime implementation is unavailable')
    folder=ROOT/bundle_id(hashes)
    if ROOT.is_symlink() or folder.is_symlink() or not folder.is_dir():raise Conflict('Pinned Harness runtime implementation is unavailable')
    result={}
    for name in FILES:
        path=folder/name
        if path.is_symlink() or not path.is_file() or path.stat().st_size>131072:raise Conflict('Pinned Harness runtime file is unavailable')
        raw=path.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=hashes[name]:raise Conflict('Pinned Harness runtime file integrity failed')
        result[name]=raw
    return result
