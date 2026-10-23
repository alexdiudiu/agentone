import base64
import re
from pathlib import PurePosixPath

IMAGE = "docker.m.daocloud.io/library/python@sha256:646fb0bca3dd3ea1bcc6feb72c17ed16eed6e10cffc732fcc1478bd3e7f02d7b"
MAX_FILE = 512 * 1024
LABEL = "agentone.provider"
SCOPE = "single-node-p1"


def safe_path(name):
    path = PurePosixPath(name)
    if not name or path.is_absolute() or ".." in path.parts or "\\" in name or "\x00" in name or len(name) > 180:
        raise ValueError("Invalid workspace path")
    if not re.fullmatch(r"[a-zA-Z0-9_./-]+", name) or str(path) != name:
        raise ValueError("Invalid workspace path")
    return "/workspace/" + name


class DockerAdapter:
    def __init__(self):
        import docker
        self.docker = docker
        self.client = docker.from_env(timeout=15)

    def owned(self, name, lease_id):
        try:
            container = self.client.containers.get(name)
        except self.docker.errors.NotFound:
            return None
        if container.labels.get(LABEL) != SCOPE or container.labels.get("agentone.lease") != lease_id:
            raise RuntimeError("Instance ownership mismatch")
        return container

    def create(self, lease):
        existing = self.owned(lease["instance_name"], lease["id"])
        if existing:
            return existing
        workspace_flags = 'rw,nosuid,nodev,exec,size=128m,mode=1777' if lease.get('task_kind') == 'byo_agent' else 'rw,nosuid,nodev,size=16m,mode=1777'
        self.client.images.get(IMAGE)  # 不隐式拉取可变镜像。
        return self.client.containers.create(
            IMAGE, command=["sleep", "600"], name=lease["instance_name"],
            labels={LABEL: SCOPE, "agentone.managed": "true", "agentone.lease": lease["id"],
                    "agentone.execution": lease["execution_id"]},
            network_mode="none", read_only=True, user="65532:65532", cap_drop=["ALL"],
            security_opt=["no-new-privileges:true"], mem_limit="512m", memswap_limit="512m",
            nano_cpus=1000000000, pids_limit=64,
            tmpfs={"/workspace": workspace_flags, "/tmp": "rw,nosuid,nodev,noexec,size=16m,mode=1777"},
            working_dir="/workspace", log_config=self.docker.types.LogConfig(type="none"))

    def evidence(self, container):
        container.reload()
        info=container.attrs;host=info['HostConfig']
        return {'runtime':'container','isolation':'shared_kernel','image':info['Image'],
                'network':host['NetworkMode'],'read_only':host['ReadonlyRootfs'],
                'user':info['Config']['User'],'cpu':host['NanoCpus']/1e9,
                'memory_mb':host['Memory']//(1024**2),'pids_limit':host['PidsLimit'],
                'cap_drop':host['CapDrop'],'security_opt':host['SecurityOpt'],
                'bind_mounts':len(host.get('Binds') or []),'tmpfs':host['Tmpfs']}

    def put_file(self, container, name, data):
        path = safe_path(name)
        if len(data) > MAX_FILE:
            raise ValueError("File too large")
        # 各路径分量以 O_NOFOLLOW 打开，避免父目录及末级符号链接。
        code = """import os,sys,base64
parts=sys.argv[1].split('/')[2:]
fd=os.open('/workspace',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 for part in parts[:-1]:
  nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd); os.close(fd); fd=nxt
 out=os.open(parts[-1],os.O_WRONLY|os.O_CREAT|os.O_TRUNC|os.O_NOFOLLOW,0o600,dir_fd=fd)
 with os.fdopen(out,'wb') as f: f.write(base64.b64decode(sys.argv[2],validate=True))
finally: os.close(fd)
"""
        # 固定输入限制为 40k，经 Base64 传参，不使用 shell，避免 exec 参数上限。
        if len(data) > 40000:
            raise ValueError("P1 input file limit is 40000 bytes")
        result = container.exec_run(["python", "-I", "-c", code, path, base64.b64encode(data).decode()])
        if result.exit_code != 0:
            raise ValueError("Workspace write rejected")

    def get_file(self, container, name):
        path = safe_path(name)
        # Engine archive 接口不能可靠读取此只读容器的 tmpfs；在来宾内有界读取，
        # 对所有路径分量使用 O_NOFOLLOW，fstat 确认普通文件后才返回字节。
        code = """import os,sys,stat,base64
parts=sys.argv[1].split('/')[2:]; fd=os.open('/workspace',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
try:
 for part in parts[:-1]:
  nxt=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd); os.close(fd); fd=nxt
 src=os.open(parts[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
 with os.fdopen(src,'rb') as f:
  assert stat.S_ISREG(os.fstat(f.fileno()).st_mode)
  data=f.read(524289); assert len(data)<=524288
  print(base64.b64encode(data).decode())
finally: os.close(fd)
"""
        result = container.exec_run(["python", "-I", "-c", code, path])
        if result.exit_code != 0:
            raise ValueError("Artifact read rejected")
        data = base64.b64decode(result.output.strip(), validate=True)
        if len(data) > MAX_FILE:
            raise ValueError("Artifact exceeds limit")
        return data

    def start_job(self, container, delay):
        # stdout 写入有界来宾 tmpfs；宿主 API 不跟随任意用户指定命令。
        code = "import subprocess,time; time.sleep({}); f=open('/workspace/job.log','wb'); p=subprocess.run(['python','-I','-B','/workspace/analyze.py'],stdout=f,stderr=subprocess.STDOUT); f.close(); raise SystemExit(p.returncode)".format(delay)
        created = self.client.api.exec_create(container.id, ["python", "-I", "-c", code])
        self.client.api.exec_start(created["Id"], detach=True)
        return created["Id"]

    def job_state(self, job):
        return self.client.api.exec_inspect(job)

    def destroy(self, lease):
        container = self.owned(lease["instance_name"], lease["id"])
        if container:
            container.remove(force=True)
        if self.owned(lease["instance_name"], lease["id"]) is not None:
            raise RuntimeError("Instance remains after deletion")

    def list_managed(self):
        return self.client.containers.list(all=True, filters={"label": f"{LABEL}={SCOPE}"})
