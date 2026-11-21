"""Run on the Ceph admin host; never print key material."""
import base64,json,subprocess,time

def ceph(*args):
 return subprocess.check_output(['ceph',*args],text=True)
subprocess.run(['kubectl','create','namespace','ceph-csi'],check=False,stdout=subprocess.DEVNULL)
# Kernel 5.10 requires legacy AES; all daemon/admin keys retain aes256k.
ceph('mon','set','auth_allowed_ciphers','aes,aes256k')
clients=[('csi-rbd-secret','csi-rbd',['mon','profile rbd','mgr','profile rbd pool=agentone-rbd','osd','profile rbd pool=agentone-rbd']),('csi-cephfs-secret','csi-cephfs',['mon','allow r','mgr','allow rw','mds','allow rw fsname=agentone-files','osd','allow rw tag cephfs *=agentone-files'])]
for name,userid,caps in clients:
 for attempt in range(5):
  try:
   records=json.loads(ceph('auth','get-or-create','client.'+userid,'--key-type','aes',*caps,'--format','json'));break
  except subprocess.CalledProcessError:
   if attempt==4:raise
   time.sleep(2)
 key=records[0]['key']
 values={'userID':userid,'userKey':key}
 if 'cephfs' in name:values.update(adminID=userid,adminKey=key)
 obj=dict(apiVersion='v1',kind='Secret',metadata=dict(name=name,namespace='ceph-csi'),type='Opaque',data={k:base64.b64encode(v.encode()).decode() for k,v in values.items()})
 subprocess.run(['kubectl','apply','-f','-'],input=json.dumps(obj),text=True,check=True,stdout=subprocess.DEVNULL)
 print('CSI_SECRET_READY',name)
