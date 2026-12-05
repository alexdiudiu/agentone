"""Build a source/test archive with pure Python pytest dependencies."""
import importlib.util,pathlib,tarfile,sys
repo=pathlib.Path(__file__).resolve().parents[2]
output=pathlib.Path(sys.argv[1])
with tarfile.open(output,'w:gz') as t:
 for base in ('agentone','tests'):
  for p in (repo/base).rglob('*'):
   if p.is_file() and '__pycache__' not in p.parts:t.add(p,arcname=str(p.relative_to(repo)),recursive=False)
 for name in ('task_ledger.py','__init__.py'):t.add(repo/'provider'/name,arcname='provider/'+name)
 for module in ('py','pytest','_pytest','iniconfig','packaging','pluggy','pygments'):
  spec=importlib.util.find_spec(module)
  if spec.submodule_search_locations:
   root=pathlib.Path(next(iter(spec.submodule_search_locations)))
   for p in root.rglob('*'):
    if p.is_file() and '__pycache__' not in p.parts:t.add(p,arcname='test_deps/'+module+'/'+str(p.relative_to(root)),recursive=False)
  else:t.add(spec.origin,arcname='test_deps/'+module+'.py')
print('packaged source and isolated test dependencies')
