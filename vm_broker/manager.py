import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from provider.vm import BASE_HASH, BASE_NAME
NAMESPACE = "urn:agentone:vm:lease:v1"


def run(args, timeout=25):
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, "LC_ALL": "C"})
    if proc.returncode:
        raise RuntimeError(proc.stderr.strip()[:1500] or "VM command failed")
    return proc.stdout.strip()


class Manager:
    def __init__(self, root="/var/lib/libvirt/images/agentone"):
        self.root = Path(root)
        self.instances = self.root / "instances"
        self.instances.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.channels = {}
        self.channel_lock = threading.RLock()

    def location(self, lease):
        for key in ("id", "execution_id"):
            if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", lease.get(key, "")):
                raise ValueError("Invalid VM lease reference")
        name = "aone-vm-" + lease["id"]
        folder = self.instances / lease["id"]
        if folder.is_symlink() or not folder.resolve().is_relative_to(self.instances.resolve()):
            raise ValueError("Invalid VM directory")
        return name, folder

    def virsh(self, *args):
        return run(["virsh", "-c", "qemu:///system", *args])

    def domain(self, lease):
        name, _ = self.location(lease)
        names = self.virsh("list", "--all", "--name").splitlines()
        if name not in names:
            return None
        xml = ET.fromstring(self.virsh("dumpxml", name))
        owner = xml.find(f"metadata/{{{NAMESPACE}}}lease")
        if owner is None or owner.get("id") != lease["id"] or owner.get("execution") != lease["execution_id"]:
            raise ValueError("VM ownership mismatch")
        return xml

    def check_marker(self, lease, folder):
        marker = folder / ".owner.json"
        if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_text()) != lease:
            raise ValueError("VM directory ownership mismatch")

    def seed(self, lease, folder):
        agent = (Path(__file__).parent / "guest_agent.py").read_text()
        service = """[Unit]
Description=Agent One isolated guest control
After=systemd-udev-settle.service
[Service]
User=agentone
WorkingDirectory=/workspace
ExecStart=/usr/bin/python3 /opt/agentone/guest_agent.py
Restart=always
RestartSec=1
NoNewPrivileges=true
[Install]
WantedBy=multi-user.target
"""
        files = [
            {"path": "/opt/agentone/guest_agent.py", "content": agent, "permissions": "0644"},
            {"path": "/etc/systemd/system/agentone-control.service", "content": service, "permissions": "0644"},
            {"path": "/etc/cloud/cloud.cfg.d/99-agentone-network.cfg", "content": "network: {config: disabled}\n", "permissions": "0644"},
        ]
        cloud = {"users": [{"name": "agentone", "uid": 1000, "lock_passwd": True, "shell": "/usr/sbin/nologin"}],
                 "ssh_pwauth": False, "disable_root": True, "package_update": False, "package_upgrade": False,
                 "write_files": files,
                 "bootcmd": [["systemctl", "mask", "--now", "systemd-networkd-wait-online.service", "snapd.seeded.service", "snapd.service", "snapd.socket"]],
                 "runcmd": [["mkdir", "-p", "/workspace"], ["chown", "agentone:agentone", "/workspace"],
                            ["chown", "agentone:agentone", "/dev/virtio-ports/org.agentone.control"],
                            ["systemctl", "daemon-reload"], ["systemctl", "enable", "--now", "agentone-control.service"]]}
        (folder / "user-data").write_text("#cloud-config\n" + json.dumps(cloud))
        (folder / "meta-data").write_text(json.dumps({"instance-id": lease["id"], "local-hostname": "agentone-vm"}))
        run(["cloud-localds", str(folder / "seed.iso"), str(folder / "user-data"), str(folder / "meta-data")])
        os.chmod(folder / "seed.iso", 0o644)

    def xml(self, lease, folder):
        name, _ = self.location(lease)
        identity = str(uuid.uuid5(uuid.NAMESPACE_URL, NAMESPACE + ":" + lease["id"]))
        # 没有 interface、宿主文件系统挂载、图形监听或任意设备透传。
        return f"""<domain type='kvm'>
<name>{name}</name><uuid>{identity}</uuid>
<metadata><a:lease xmlns:a='{NAMESPACE}' id='{lease['id']}' execution='{lease['execution_id']}'/></metadata>
<sysinfo type='smbios'><system><entry name='serial'>ds=nocloud</entry></system></sysinfo>
<memory unit='MiB'>768</memory><currentMemory unit='MiB'>768</currentMemory><vcpu placement='static'>1</vcpu>
<os><type arch='x86_64' machine='q35'>hvm</type><loader readonly='yes' type='pflash'>/usr/share/OVMF/OVMF_CODE_4M.fd</loader><nvram template='/usr/share/OVMF/OVMF_VARS_4M.fd'/><boot dev='hd'/><smbios mode='sysinfo'/></os>
<features><acpi/><apic/></features><cpu mode='host-passthrough'/>
<on_poweroff>destroy</on_poweroff><on_reboot>restart</on_reboot><on_crash>destroy</on_crash>
<devices><emulator>/usr/bin/qemu-system-x86_64</emulator>
<disk type='file' device='disk'><driver name='qemu' type='qcow2'/><source file='{folder}/disk.qcow2'/><target dev='vda' bus='virtio'/></disk>
<disk type='file' device='cdrom'><driver name='qemu' type='raw'/><source file='{folder}/seed.iso'/><target dev='sda' bus='sata'/><readonly/></disk>
<controller type='virtio-serial' index='0'/>
<channel type='unix'><source mode='bind' path='{folder}/control.sock'/><target type='virtio' name='org.agentone.control'/></channel>
<serial type='file'><source path='{folder}/console.log'/><target port='0'/></serial>
<memballoon model='none'/><rng model='virtio'><backend model='random'>/dev/urandom</backend></rng>
</devices></domain>"""

    def guest(self, lease, request, timeout=15):
        _, folder = self.location(lease)
        self.domain_required(lease)
        with self.channel_lock:
            try:
                if lease['id'] not in self.channels:
                    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    connection.settimeout(timeout)
                    try:
                        connection.connect(str(folder / 'control.sock'))
                    except BaseException:
                        connection.close()
                        raise
                    self.channels[lease['id']] = (connection, connection.makefile('rb'))
                connection, stream = self.channels[lease['id']]
                connection.settimeout(timeout)
                request_id = uuid.uuid4().hex
                connection.sendall((json.dumps({**request, 'request_id': request_id}, separators=(',', ':')) + '\n').encode())
                for _ in range(20):
                    raw = stream.readline(2 * 1024 * 1024 + 1)
                    if len(raw) > 2 * 1024 * 1024 or not raw.endswith(b'\n'):
                        raise ValueError('Guest control response exceeds limit or incomplete')
                    response = json.loads(raw)
                    if response.get('request_id') == request_id:
                        break
                else:
                    raise ValueError('Guest response correlation failed')
            except BaseException:
                self.close_channel(lease)
                raise
        if not response.get("ok"):
            raise RuntimeError("Guest control failed: " + str(response.get("error")))
        return response["result"]

    def close_channel(self, lease):
        with self.channel_lock:
            channel = self.channels.pop(lease['id'], None)
            if channel:
                channel[1].close()
                channel[0].close()

    def domain_required(self, lease):
        xml = self.domain(lease)
        if xml is None:
            raise ValueError("VM not found")
        return xml

    def create(self, lease):
        with self.lock:
            started = time.monotonic()
            name, folder = self.location(lease)
            xml = self.domain(lease)
            if xml is None:
                base = self.root / "base" / BASE_NAME
                with base.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "sha256").hexdigest()
                if digest != BASE_HASH:
                    raise ValueError("VM base image drift")
                if folder.exists():
                    self.check_marker(lease, folder)
                else:
                    folder.mkdir(mode=0o755)
                    (folder / ".owner.json").write_text(json.dumps(lease))
                # Broker 只接受需要的两个引用字段，所有权 marker 固定且不含凭据。
                if not (folder / "disk.qcow2").exists():
                    run(["qemu-img", "create", "-f", "qcow2", "-F", "qcow2", "-b", str(base), str(folder / "disk.qcow2"), "4G"])
                if not (folder / "seed.iso").exists():
                    self.seed(lease, folder)
                import grp
                os.chown(folder, 0, grp.getgrnam("libvirt-qemu").gr_gid)
                os.chmod(folder, 0o1770)
                definition = folder / "domain.xml"
                definition.write_text(self.xml(lease, folder))
                self.virsh("define", str(definition))
            state = self.virsh("domstate", name)
            if "shut off" in state:
                self.virsh("start", name)
            until = time.monotonic() + 150
            while time.monotonic() < until:
                try:
                    info = self.guest(lease, {"op": "ping"}, timeout=2)
                    info.update({"domain": name, "image_sha256": BASE_HASH,
                                 "boot_ms": round((time.monotonic() - started) * 1000, 1)})
                    return info
                except (OSError, ValueError, RuntimeError):
                    time.sleep(0.5)
            raise TimeoutError("VM guest did not become ready in 150 seconds")

    def destroy(self, lease):
        with self.lock:
            name, folder = self.location(lease)
            xml = self.domain(lease)
            self.close_channel(lease)
            if xml is not None:
                state = self.virsh("domstate", name)
                if "shut off" not in state:
                    self.virsh("destroy", name)
                self.virsh("undefine", name, "--nvram")
            if self.domain(lease) is not None:
                raise RuntimeError("VM remains registered")
            if folder.exists():
                self.check_marker(lease, folder)
                shutil.rmtree(folder)
            return {"released": True}

    def capabilities(self):
        base = self.root / 'base' / BASE_NAME
        if base.is_symlink() or not base.is_file():
            raise ValueError('VM base image unavailable')
        with base.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if digest != BASE_HASH:
            raise ValueError('VM base image mismatch')
        self.virsh('list', '--all', '--name')
        return {'image_sha256': digest}

    def list_managed(self):
        names = self.virsh("list", "--all", "--name").splitlines()
        results = []
        for name in names:
            if not name.startswith("aone-vm-"):
                continue
            xml = ET.fromstring(self.virsh("dumpxml", name))
            owner = xml.find(f"metadata/{{{NAMESPACE}}}lease")
            if owner is not None:
                results.append({"domain": name, "lease_id": owner.get("id"), "execution_id": owner.get("execution")})
        return results
