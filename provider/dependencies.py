"""Allowlisted immutable dependency profiles and bounded guest transfer."""
import base64
import hashlib
import json
import os
import stat
import time
import zipfile
from pathlib import Path, PurePosixPath
from . import dependency_guest


class ProvisionAbort(RuntimeError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def profile(name):
    if name == 'stdlib-v1':
        return {'id':'stdlib-v1','sha256':None}
    catalog = json.loads(Path(__file__).with_name('dependency_profiles.json').read_text())
    if name not in catalog:
        raise ValueError('Unsupported dependency profile')
    return {'id': name, **catalog[name]}


def validate_abi(info, spec):
    if any(info.get(key) != spec[key] for key in ('python','implementation','system','machine')):
        raise ValueError('Dependency ABI mismatch')
    libc = info.get('libc', [])
    try:
        matches = len(libc)==2 and libc[0]=='glibc' and tuple(map(int,libc[1].split('.')[:2])) >= (2,17)
    except (ValueError,TypeError):
        matches = False
    if not matches:
        raise ValueError('Dependency libc mismatch')


def validate_zip(path):
    with zipfile.ZipFile(path) as archive:
        items = archive.infolist()
        if len(items)>6000 or sum(x.file_size for x in items)>96*1024**2:
            raise ValueError('Dependency archive expansion exceeds limit')
        seen=set()
        for item in items:
            raw=item.filename.rstrip('/');name=PurePosixPath(raw)
            mode=stat.S_IFMT(item.external_attr>>16)
            if not raw or name.is_absolute() or str(name)!=raw or '..' in name.parts or '\\' in raw or '\x00' in raw or raw in seen or mode not in (0,stat.S_IFREG,stat.S_IFDIR):
                raise ValueError('Unsafe dependency archive entry')
            seen.add(raw)


class Dependencies:
    def __init__(self, root=None):
        self.root = Path(root or os.environ.get('PROVIDER_DEPENDENCIES','/opt/agent-one-dependencies'))

    def checked_path(self, spec):
        path = self.root / (spec['id']+'.zip')
        if path.is_symlink() or not path.is_file() or path.stat().st_size>24*1024**2:
            raise ValueError('Dependency archive missing or exceeds limit')
        with path.open('rb') as stream:
            if hashlib.file_digest(stream,'sha256').hexdigest()!=spec['sha256']:
                raise ValueError('Dependency archive checksum mismatch')
        validate_zip(path)
        return path

    def install(self, instance, name, expected_hash, check):
        started=time.monotonic()
        spec=profile(name)
        if spec['id']=='stdlib-v1':
            return None
        if spec['sha256']!=expected_hash:
            raise ValueError('Pinned dependency profile drift')
        path=self.checked_path(spec)
        def execute(code,*args):
            value=instance.exec_run(['python3','-I','-c',code,*args])
            if value.exit_code:
                raise ValueError('Guest dependency operation failed')
            return value.output
        check()
        abi=json.loads(execute(dependency_guest.ABI));validate_abi(abi,spec)
        execute(dependency_guest.INIT)
        size=path.stat().st_size;offset=0
        # No append retries: an unknown response must not duplicate a chunk.
        with path.open('rb') as stream:
            while data:=stream.read(24000):
                check()
                execute(dependency_guest.APPEND,str(offset),base64.b64encode(data).decode())
                offset+=len(data)
        check()
        info=json.loads(execute(dependency_guest.EXTRACT,spec['sha256'],str(size)))
        if info['verified_sha256']!=spec['sha256']:
            raise ValueError('Guest dependency checksum mismatch')
        return {**info,'profile':name,'abi':abi,'archive_bytes':size,'chunks':(size+23999)//24000,'provision_seconds':round(time.monotonic()-started,3)}
