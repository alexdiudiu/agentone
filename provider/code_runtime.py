"""Fixed guest programs. User source executes only inside a managed container."""
RUN = r'''
import base64,os,resource,subprocess,sys
resource.setrlimit(resource.RLIMIT_FSIZE,(1048576,1048576))
resource.setrlimit(resource.RLIMIT_CPU,(8,8))
resource.setrlimit(resource.RLIMIT_CORE,(0,0))
source=base64.b64decode(sys.argv[1],validate=True).decode('utf-8')
fd=os.open('/workspace/result.log',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
with os.fdopen(fd,'wb') as output:
    result=subprocess.run(['python3','-I','-B','-c',source],stdin=subprocess.DEVNULL,stdout=output,stderr=subprocess.STDOUT)
raise SystemExit(result.returncode if 0<=result.returncode<=255 else 1)
'''
READ = r'''
import base64,json,os,stat
root=os.open('/workspace',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
    fd=os.open('result.log',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=root)
    with os.fdopen(fd,'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):raise ValueError('Not a regular file')
        data=stream.read(4097)
    print(json.dumps({'data':base64.b64encode(data[:4096]).decode(),'truncated':len(data)>4096}))
finally:os.close(root)
'''
