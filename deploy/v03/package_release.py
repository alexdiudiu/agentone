"""Content-addressed stage snapshot, including new runtime sources but never private data."""
import hashlib,io,json,tarfile
from pathlib import Path
root=Path(__file__).resolve().parents[2]
paths=[]
for folder in ['provider','console','examples','vm_broker','runtime-compat']:
    paths += [p for p in (root/folder).rglob('*') if p.is_file() and not p.is_symlink() and '__pycache__' not in p.parts and p.suffix in ('.py','.js','.css','.html','.json','.lock','.txt','.md')]
paths += [root/'VERSION',root/'validation/v03_candidate_migration.py',root/'validation/v03_release_smoke.py',root/'deploy/v03/release_cutover.py']
paths += [root/'validation/v03_stage2_smoke.py',root/'validation/v03_candidate_final.py',root/'validation/v03_memory_restore.py',root/'validation/v03_release_recovery.py',root/'deploy/v03/browser-seccomp.json',root/'deploy/v03/browser.apparmor']
raws={str(p.relative_to(root)):p.read_bytes() for p in sorted(paths)}
hashes={n:hashlib.sha256(raw).hexdigest() for n,raw in raws.items()}
revision=hashlib.sha256(json.dumps(hashes,sort_keys=True).encode()).hexdigest()[:12]
manifest={'product_version':'0.3.0','component_version':'0.12.0','schema':18,'source_revision':revision,'source_sha256':hashes,'availability':{'provider_templates':True,'harness':True,'browser':True,'code_execution':True,'mcp_remote':True,'memory_longterm':True}}
raws['STAGE-RELEASE.json']=(json.dumps(manifest,indent=2)+'\n').encode()
raws['Provider.Dockerfile']=b'ARG BASE\nFROM ${BASE}\nCOPY --chown=10001:10001 provider /app/provider\nCOPY --chown=10001:10001 examples /app/examples\nCOPY --chown=10001:10001 validation /app/validation\nCOPY --chown=10001:10001 runtime-compat /app/runtime-compat\nCOPY --chown=10001:10001 deploy/v03/browser-seccomp.json deploy/v03/browser.apparmor /app/deploy/v03/\nCOPY STAGE-RELEASE.json VERSION /app/\n'
raws['Console.Dockerfile']=b'ARG BASE\nFROM ${BASE}\nCOPY --chown=10001:10001 console /app/console\nCOPY --chown=10001:10001 examples /app/examples\nCOPY STAGE-RELEASE.json VERSION /app/\n'
out=root/'build'/('agentone-v03-release-'+revision+'.tar.gz');out.parent.mkdir(exist_ok=True)
with tarfile.open(out,'w:gz') as archive:
    for name,raw in raws.items():
        info=tarfile.TarInfo(name);info.size=len(raw);info.mode=0o644;info.mtime=0;archive.addfile(info,io.BytesIO(raw))
manifest.update(archive=str(out),archive_sha256=hashlib.sha256(out.read_bytes()).hexdigest())
(root/'evidence/v03/v03-release-package.json').write_text(json.dumps(manifest,indent=2)+'\n');print(json.dumps({'archive':str(out),'sha256':manifest['archive_sha256'],'revision':revision,'files':len(raws)}))
