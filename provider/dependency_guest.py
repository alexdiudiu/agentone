"""Fixed standard-library guest dependency operations, never executed on host."""
ABI = "import json,sys,platform;print(json.dumps(dict(python=list(sys.version_info[:2]),implementation=platform.python_implementation(),machine=platform.machine(),system=platform.system(),libc=platform.libc_ver())))"
INIT = "import os;f=os.open('/workspace/dependency.zip',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600);os.close(f)"
APPEND = '''import os,sys,base64,stat
chunk=base64.b64decode(sys.argv[2],validate=True)
assert len(chunk)<=24000
fd=os.open('/workspace/dependency.zip',os.O_WRONLY|os.O_NOFOLLOW)
try:
 assert stat.S_ISREG(os.fstat(fd).st_mode) and os.fstat(fd).st_size==int(sys.argv[1])
 os.lseek(fd,int(sys.argv[1]),os.SEEK_SET)
 while chunk:
  written=os.write(fd,chunk)
  if not written: raise OSError('incomplete dependency write')
  chunk=chunk[written:]
finally: os.close(fd)
'''
EXTRACT = '''import os,sys,hashlib,zipfile,stat,pathlib,shutil,json
path='/workspace/dependency.zip'
assert os.stat(path,follow_symlinks=False).st_size==int(sys.argv[2])<=25165824
with open(path,'rb') as stream: assert hashlib.file_digest(stream,'sha256').hexdigest()==sys.argv[1]
os.mkdir('/workspace/vendor',0o700)
seen=set();total=0
with zipfile.ZipFile(path) as archive:
 infos=archive.infolist();assert len(infos)<=6000
 assert sum(x.file_size for x in infos)<=100663296
 for item in infos:
  raw=item.filename.rstrip('/')
  name=pathlib.PurePosixPath(raw)
  assert raw and not name.is_absolute() and '\\\\' not in raw and '\\x00' not in raw
  assert str(name)==raw and '..' not in name.parts and raw not in seen
  seen.add(raw)
  mode=stat.S_IFMT(item.external_attr>>16)
  assert mode in (0,stat.S_IFREG,stat.S_IFDIR)
  fd=os.open('/workspace/vendor',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
  try:
   for part in name.parts[:-1] if not item.is_dir() else name.parts:
    try: os.mkdir(part,0o700,dir_fd=fd)
    except FileExistsError: pass
    nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=nxt
   if item.is_dir(): continue
   assert mode!=stat.S_IFDIR
   out=os.open(name.parts[-1],os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
   count=0
   with os.fdopen(out,'wb') as target,archive.open(item) as source:
    while True:
     chunk=source.read(65536)
     if not chunk: break
     count+=len(chunk);total+=len(chunk)
     assert count<=item.file_size and total<=100663296
     target.write(chunk)
  finally: os.close(fd)
os.unlink(path)
print(json.dumps({'verified_sha256':sys.argv[1],'files':len(infos),'unpacked_bytes':total}))
'''
