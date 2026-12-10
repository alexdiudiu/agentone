"""Plan/apply exact obsolete AgentOne image-archive cleanup; no runtime prune."""
import hashlib,json,os,pathlib,socket,sys,tarfile
ROOT=pathlib.Path('/root')
PLAN=ROOT/'agentone-backups/root-cleanup-20261209-plan.json'
KEEP=('v61-preview-20261207-39.tar','v61-preview-20261207-46.tar','p3-hardening-v3.tar')
def candidate(p):
 return p.suffix=='.tar' and not p.is_symlink() and p.is_file() and p.stat().st_size>128*1024**2 and 'agentone-backups' not in p.parts and not any(p.name.endswith(x) for x in KEEP)
if sys.argv[-1]=='plan':
 items=[];skipped=[]
 for base in ROOT.glob('agentone*'):
  if base.is_symlink():continue
  for p in ([base] if base.is_file() else base.rglob('*.tar')):
   if not candidate(p):continue
   try:
    with tarfile.open(p,'r:') as t:
     try:m=t.getmember('manifest.json')
     except KeyError:m=t.getmember('index.json')
     assert m.isfile() and m.size<8*1024**2
     assert isinstance(json.load(t.extractfile(m)),(dict,list))
   except Exception:
    skipped.append(str(p));continue
   st=p.stat();items.append({'path':str(p),'bytes':st.st_size,'mtime_ns':st.st_mtime_ns,'inode':st.st_ino,'device':st.st_dev})
 selected={x['path'] for x in items};opened=set()
 for proc in pathlib.Path('/proc').glob('[0-9]*'):
  try:
   for fd in (proc/'fd').iterdir():
    try:
     target=os.readlink(fd)
     if target in selected:opened.add(target)
    except OSError:pass
  except OSError:pass
 assert not opened,'candidate currently open; refuse cleanup'
 os.umask(0o077);PLAN.parent.mkdir(parents=True,exist_ok=True)
 result={'node':socket.gethostname(),'items':items,'bytes':sum(x['bytes'] for x in items),'unrecognized_retained':skipped}
 PLAN.write_text(json.dumps(result,sort_keys=True))
 print(json.dumps({'node':result['node'],'image_archives':len(items),'reclaim_bytes':result['bytes'],'unrecognized_retained':len(skipped),'plan':str(PLAN)}),flush=True)
elif sys.argv[-1]=='apply':
 plan=json.loads(PLAN.read_text());assert plan['node']==socket.gethostname()
 for x in plan['items']:
  p=pathlib.Path(x['path']);assert candidate(p)
  s=p.stat();assert (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns)==(x['device'],x['inode'],x['bytes'],x['mtime_ns'])
 for x in plan['items']:pathlib.Path(x['path']).unlink()
 receipt=PLAN.with_name('root-cleanup-20261209-complete.json')
 receipt.write_text(json.dumps({'node':plan['node'],'removed':len(plan['items']),'bytes':plan['bytes'],'plan_sha256':hashlib.sha256(PLAN.read_bytes()).hexdigest()},sort_keys=True))
 print(receipt.read_text(),flush=True);os.system('df -h /')
else:raise SystemExit('use plan or apply')
