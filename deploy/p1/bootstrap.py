"""生成一次性测试身份文件；仅服务器本地执行，绝不打印令牌。"""
import json
import os
import secrets
from pathlib import Path

os.umask(0o077)
root = Path("/etc/agent-one-lab")
root.mkdir(exist_ok=True, mode=0o700)
path = root / "users.json"
if not path.exists():
    content = {uid: {"role": role, "token": secrets.token_urlsafe(36)}
               for uid, role in (("user-a", "user"), ("user-b", "user"), ("admin", "admin"))}
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as out:
        json.dump(content, out)
os.chown(path, 10001, 10001)
data = Path("/var/lib/agent-one-lab")
data.mkdir(exist_ok=True, mode=0o700)
os.chown(data, 10001, 10001)
print("Test identities ready; tokens are not printed")
