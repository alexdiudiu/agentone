"""Freeze a reviewable rc.1 source package; no network, deployment, data or secrets."""
import gzip,hashlib,io,json,tarfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
VERSION='0.4.0-rc.1'

def main():
    reports={name:json.loads((ROOT/path).read_text()) for name,path in {
        'engineering':'evidence/v04/v46-engineering-tests.json','dom':'evidence/v04/v46-ui-tests.json',
        'sdk':'evidence/v04/v44c-sdk-real.json','runtime':'evidence/v04/v46-runtime.json'}.items()}
    assert all(r['passed'] for r in reports.values()) and reports['runtime']['resources']['model_calls']<=6
    assert reports['runtime']['production_schema_after']==18 and reports['runtime']['production_source_unchanged']
    paths=[]
    for directory in ['provider','console','examples','vm_broker','runtime-compat']:
        paths += [p for p in (ROOT/directory).rglob('*') if p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(ROOT) and '__pycache__' not in p.parts and p.suffix in {'.py','.js','.css','.html','.svg','.json','.lock','.txt','.md'}]
    paths += [ROOT/p for p in ['validation/v03_candidate_migration.py','validation/v04_release_preflight.py','deploy/v04/cutover.py']]
    raws={str(p.relative_to(ROOT)):p.read_bytes() for p in sorted(set(paths))}
    # Runtime proof and release core must match; version labels are the only overlays below.
    for name,sha in reports['runtime']['source_sha256'].items():
        if name.startswith(('provider/','vm_broker/','runtime-compat/','examples/standard_loop/')):
            assert hashlib.sha256(raws[name]).hexdigest()==sha,'Runtime-tested core changed: '+name
    overlays={}
    api=raws['provider/api.py'].decode()
    for old,new in [('version="0.12.0"','version="0.13.0"'),('"version": "0.12.0"','"version": "0.13.0"'),('"product_version":"0.3.0"','"product_version":"'+VERSION+'"')]:
        assert old in api;api=api.replace(old,new)
    overlays['provider/api.py']={'workspace_sha256':hashlib.sha256(raws['provider/api.py']).hexdigest(),'changes':'Component 0.13.0 and candidate product version labels only'};raws['provider/api.py']=api.encode()
    page=raws['console/v2_static/index.html'].decode();assert 'v0.3.0' in page
    overlays['console/v2_static/index.html']={'workspace_sha256':hashlib.sha256(raws['console/v2_static/index.html']).hexdigest(),'changes':'Visible version labels only'}
    raws['console/v2_static/index.html']=page.replace('v0.3.0','v'+VERSION).replace('V0.3.0','V'+VERSION).encode();raws['VERSION']=(VERSION+'\n').encode()
    raws['Provider.Dockerfile']=b'ARG BASE\nFROM ${BASE}\nCOPY --chown=10001:10001 provider /app/provider\nCOPY --chown=10001:10001 examples /app/examples\nCOPY --chown=10001:10001 validation /app/validation\nCOPY --chown=10001:10001 runtime-compat /app/runtime-compat\nCOPY RELEASE.json VERSION /app/\n'
    raws['Console.Dockerfile']=b'ARG BASE\nFROM ${BASE}\nCOPY --chown=10001:10001 console /app/console\nCOPY --chown=10001:10001 examples /app/examples\nCOPY RELEASE.json VERSION /app/\n'
    hashes={name:hashlib.sha256(raw).hexdigest() for name,raw in raws.items()};revision=hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()[:12]
    manifest={'product_version':VERSION,'component_version':'0.13.0','schema':22,'source_revision':revision,'source_sha256':hashes,'version_overlays':overlays,
        'base_images':{'provider':'sha256:59f31fc10a956dcd8e3392e951e3160f6091699d41fad3b0a761225939b95070','console':'sha256:67f8351ef2703892ed2fddaca483d03985e9b86e540eea9cc322940b6dd08aec'},
        'gates':{'engineering':True,'engineering_tests':reports['engineering']['tests'],'isolated_dom':True,'dom_tests':reports['dom']['tests'],'real_sdk':True,'real_vm_model':True,'real_model_calls':reports['runtime']['resources']['model_calls'],'actual_browser':False},
        'status':'PREPARED_NOT_DEPLOYED','browser_gate':'pending; candidate mode only; actual browser validation remains outstanding',
        'runtime_candidate_archive_sha256':reports['runtime']['archive_sha256']}
    raws['RELEASE.json']=(json.dumps(manifest,indent=2)+'\n').encode()
    target=ROOT/'build'/('agentone-v04-rc1-'+revision+'.tar.gz');target.parent.mkdir(exist_ok=True)
    with target.open('wb') as output,gzip.GzipFile(filename='',mode='wb',fileobj=output,mtime=0) as compressed,tarfile.open(fileobj=compressed,mode='w') as archive:
        for name,raw in sorted(raws.items()):
            entry=tarfile.TarInfo(name);entry.size=len(raw);entry.mode=0o644;entry.mtime=0;archive.addfile(entry,io.BytesIO(raw))
    manifest.update(archive=str(target),archive_sha256=hashlib.sha256(target.read_bytes()).hexdigest(),archive_bytes=target.stat().st_size,files=len(raws))
    (ROOT/'evidence/v04/v46-release-package.json').write_text(json.dumps(manifest,indent=2)+'\n')
    print(json.dumps({k:v for k,v in manifest.items() if k not in {'source_sha256','version_overlays'}},indent=2))

if __name__=='__main__':main()
