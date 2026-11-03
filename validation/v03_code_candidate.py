"""Fixed real code-runtime proofs; no model, credentials, or business files."""
import json
import sys
from provider.code_adapter import CodeAdapter,PROFILE


def main():
    mode,eid=sys.argv[1:3]
    adapter=CodeAdapter('/proof')
    row={'id':'caplease-'+eid,'execution_id':eid,'instance_name':'aone-cap-'+eid,'purpose':'code','runtime_kind':'container','template':PROFILE}
    if mode=='recover':
        row.update(json.loads(sys.argv[3]));print(json.dumps({'cleanup':adapter.reconcile_and_destroy(row)}));return
    row.update(adapter.create(row))
    if mode=='leave':print(json.dumps({'resource':row}));return
    try:
        c=adapter.owned(row);c.reload();h=c.attrs['HostConfig']
        isolation={'network':h['NetworkMode'],'read_only':h['ReadonlyRootfs'],'user':c.attrs['Config']['User'],
                   'mounts':len(h.get('Binds') or []),'cpu':h['NanoCpus']/1e9,'memory_mb':h['Memory']//1024**2,
                   'pids_limit':h['PidsLimit'],'cap_drop':h['CapDrop'],'security_opt':h['SecurityOpt']}
        source="""import socket,json,os
s=socket.socket();s.settimeout(.2)
try:s.connect(('1.1.1.1',443));blocked=False
except OSError:blocked=True
finally:s.close()
print(json.dumps({'total':sum([6,12,24]),'network_denied':blocked,'uid':os.getuid()}))
"""
        if mode=='timeout':source='while True: pass'
        if mode=='truncated':source="print('x'*9000)"
        checks=0
        def check():
            nonlocal checks
            checks+=1
            if mode=='cancel' and checks>=2:raise InterruptedError('fixed proof cancellation')
        if mode=='cancel':
            try:adapter.execute(row,'import time;time.sleep(60)',check=check)
            except InterruptedError:result={'status':'canceled'}
            else:raise AssertionError('Cancellation not propagated')
        else:result=adapter.execute(row,source,timeout_seconds=1 if mode=='timeout' else 10)
        if mode=='normal':
            value=json.loads(result['text']);passed=result['status']=='completed' and result['exit_code']==0 and value=={'total':42,'network_denied':True,'uid':65532}
        elif mode=='truncated':passed=result['status']=='completed' and result['truncated'] and len(result['text'].encode())==4096
        else:passed=result['status']==('timeout' if mode=='timeout' else 'canceled')
        cleanup=adapter.reconcile_and_destroy(row)
        passed=passed and all(cleanup.values()) and isolation['network']=='none' and isolation['read_only'] and isolation['mounts']==0
        print(json.dumps({'passed':passed,'result':result if mode!='truncated' else {'status':result['status'],'truncated':result['truncated'],'output_bytes':len(result['text'].encode())},'isolation':isolation,'cleanup':cleanup}))
    finally:adapter.reconcile_and_destroy(row)


if __name__=='__main__':main()
