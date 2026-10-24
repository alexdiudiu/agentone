"""Package only tracked runtime and deployment sources; never secrets or local data."""
import hashlib,json,subprocess,tarfile
from pathlib import Path
root=Path(__file__).resolve().parents[2]
rev=subprocess.check_output(['git','rev-parse','--short=12','HEAD'],cwd=root,text=True).strip()
files=subprocess.check_output(['git','ls-files','-z'],cwd=root).decode().split('\0')
selected=[f for f in files if f and (f.startswith(('provider/','examples/','console/','deploy/v02/')) or f=='.dockerignore' or f.startswith('validation/v02_remote'))]
dirty=subprocess.check_output(['git','diff','HEAD','--name-only','--',*selected],cwd=root,text=True)
if dirty:raise SystemExit('Commit runtime sources before packaging')
p=root/'build'/('v02-'+rev+'.tar.gz');p.parent.mkdir(exist_ok=True)
with tarfile.open(p,'w:gz') as t:
 for f in selected:
  source=root/f
  if source.is_symlink() or not source.is_file():raise ValueError('Only regular sources allowed')
  t.add(source,arcname=f,recursive=False)
result={'revision':rev,'archive':str(p),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'files':len(selected)}
(p.with_suffix('.json')).write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result))
