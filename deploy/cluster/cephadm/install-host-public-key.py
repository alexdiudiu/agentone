"""Install only cephadm's public host-management key, preserving existing keys."""
import json
import shlex
import subprocess

key = subprocess.check_output(['ssh', '-S', '/tmp/agentone-ssh-11', 'root@172.16.3.11',
                               'cat /etc/ceph/ceph.pub'], text=True).strip()
assert key.startswith(('ssh-rsa ', 'ssh-ed25519 ')) and '\n' not in key
remote = '''import json,sys,os,shutil
from pathlib import Path
key=json.load(sys.stdin)["public_key"]
key='from="172.16.3.11,172.16.3.12,172.16.3.14,172.16.3.15",no-agent-forwarding,no-port-forwarding,no-X11-forwarding,no-pty ' + key
directory=Path("/root/.ssh");directory.mkdir(mode=0o700,exist_ok=True);directory.chmod(0o700)
p=directory/"authorized_keys"
backup=Path("/root/agentone-bootstrap-backup-20261119/authorized_keys-before-cephadm")
if p.exists() and not backup.exists():shutil.copy2(p,backup);backup.chmod(0o600)
old=p.read_text() if p.exists() else ""
if key not in old.splitlines():p.write_text(old.rstrip()+"\\n"+key+"\\n")
p.chmod(0o600)
print("CEPHADM_PUBLIC_KEY_INSTALLED")
'''
for suffix in ['12', '14', '15']:
    subprocess.run(['ssh', '-S', '/tmp/agentone-ssh-' + suffix, 'root@172.16.3.' + suffix,
                    'python3 -c ' + shlex.quote(remote)], input=json.dumps({'public_key': key}).encode(), check=True)
