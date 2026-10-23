import hashlib,json,pathlib,zipfile
root=pathlib.Path('/out');vendor=root/'vendor';target=root/'langgraph-v1.zip'
with zipfile.ZipFile(target,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
    for path in sorted(vendor.rglob('*')):
        if path.is_file() and '__pycache__' not in path.parts and path.suffix!='.pyc':
            assert not path.is_symlink()
            info=zipfile.ZipInfo(path.relative_to(vendor).as_posix(),date_time=(2020,1,1,0,0,0))
            info.compress_type=zipfile.ZIP_DEFLATED;info.external_attr=0o100644<<16
            archive.writestr(info,path.read_bytes())
with zipfile.ZipFile(target) as archive:
    size=sum(x.file_size for x in archive.infolist());count=len(archive.infolist())
assert target.stat().st_size<=24*1024**2 and size<=96*1024**2 and count<=6000
result={'profile':'langgraph-v1','sha256':hashlib.sha256(target.read_bytes()).hexdigest(),'archive_bytes':target.stat().st_size,'unpacked_bytes':size,'files':count,'python':[3,12],'system':'Linux','machine':'x86_64','packages':json.loads((root/'wheel-manifest.json').read_text())}
(root/'bundle-manifest.json').write_text(json.dumps(result,indent=2)+'\n')
print('BUNDLE_READY',json.dumps({k:v for k,v in result.items() if k!='packages'}),flush=True)
